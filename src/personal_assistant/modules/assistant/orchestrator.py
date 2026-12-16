from __future__ import annotations

import json
import logging

from openai import AsyncOpenAI

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory
from personal_assistant.modules.conversations import conversation_service

from .prompt import build_system_instructions
from .tools import FUNCTION_TOOLS, execute_tool

logger = logging.getLogger(__name__)


class Assistant:
    def __init__(self) -> None:
        self._client: AsyncOpenAI | None = None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            api_key = settings.openai_api_key.get_secret_value()
            if not api_key:
                raise RuntimeError("Set OPENAI_API_KEY in your .env file.")
            self._client = AsyncOpenAI(
                api_key=api_key,
                timeout=35.0,
                max_retries=2,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def answer(
        self,
        *,
        discord_user_id: str,
        conversation_id: str,
        user_message: str,
    ) -> str:
        async with SessionFactory() as session:
            await conversation_service.add_message(
                session,
                discord_user_id=discord_user_id,
                conversation_id=conversation_id,
                role="user",
                content=user_message,
            )
            history = await conversation_service.get_recent_messages(
                session,
                conversation_id=conversation_id,
            )

        instructions = build_system_instructions()
        input_items: list[dict] = history

        for _round in range(4):
            response = await self.client.responses.create(
                model=settings.openai_model,
                instructions=instructions,
                input=input_items,
                tools=FUNCTION_TOOLS,
                store=False,
            )

            function_calls = [item for item in response.output if item.type == "function_call"]
            if not function_calls:
                answer = (response.output_text or "I couldn't generate a response.").strip()
                async with SessionFactory() as session:
                    await conversation_service.add_message(
                        session,
                        discord_user_id=discord_user_id,
                        conversation_id=conversation_id,
                        role="assistant",
                        content=answer,
                    )
                return answer

            # Preserve the assistant's function-call items, then append one result per call.
            input_items.extend(response.output)
            for call in function_calls:
                result = await execute_tool(
                    name=call.name,
                    arguments=call.arguments,
                    discord_user_id=discord_user_id,
                )
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": json.dumps(result, ensure_ascii=False),
                    }
                )

        raise RuntimeError(
            "The assistant reached its tool-call limit without producing a final answer."
        )


assistant = Assistant()

"""Pipeline step that turns exact reset commands ("reset", "clear", "start new", ...) into the reset_chat intent.

The classifier reads short commands unreliably: after a finished trip "clear" was taken as a "no",
"restart" as an edit and "reset" fell to the fallback. The whole message must match, so a sentence that
merely contains one of these words is untouched. It runs last, after the classifier and the fallback.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Text

from rasa.engine.graph import ExecutionContext, GraphComponent
from rasa.engine.recipes.default_recipe import DefaultV1Recipe
from rasa.engine.storage.resource import Resource
from rasa.engine.storage.storage import ModelStorage
from rasa.shared.constants import INTENT_MESSAGE_PREFIX
from rasa.shared.nlu.training_data.message import Message

RESET_COMMAND = re.compile(
    r"^\s*(?:please\s+|let'?s\s+|can\s+we\s+|i\s+want\s+to\s+)?"
    r"(?:reset(?:\s+(?:it|all|everything|chat|the\s+chat|conversation|the\s+conversation))?"
    r"|restart(?:\s+(?:it|chat|the\s+chat|conversation))?"
    r"|start\s+(?:over|again|fresh|afresh|from\s+scratch)"
    r"|start\s+(?:a\s+)?new(?:\s+(?:one|chat|trip|conversation|search))?"
    r"|begin\s+again"
    r"|clear(?:\s+(?:it|all|everything|chat|the\s+chat|conversation|the\s+conversation|this))?"
    r"|new\s+(?:trip|chat|conversation|search|one)"
    r"|exit|quit)"
    r"(?:\s+please)?\s*[.!]*\s*$",
    re.IGNORECASE,
)


@DefaultV1Recipe.register(DefaultV1Recipe.ComponentType.INTENT_CLASSIFIER, is_trainable=False)
class ResetCommandComponent(GraphComponent):
    """Sets the intent to reset_chat (confidence 1.0) when the whole message is a reset command."""

    @classmethod
    def create(
        cls,
        config: Dict[Text, Any],
        model_storage: ModelStorage,
        resource: Resource,
        execution_context: ExecutionContext,
    ) -> "ResetCommandComponent":
        return cls()

    def process(self, messages: List[Message]) -> List[Message]:
        for message in messages:
            text = message.get("text") or ""
            if text.startswith(INTENT_MESSAGE_PREFIX) or not RESET_COMMAND.match(text):
                continue
            intent = {"name": "reset_chat", "confidence": 1.0}
            message.set("intent", intent, add_to_output=True)
            message.set("intent_ranking", [intent], add_to_output=True)
        return messages

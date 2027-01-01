"""Spell correction as a Rasa NLU pipeline step, using character n-gram TF-IDF and cosine similarity.

It runs before DIET in config.yml, so a typo is fixed before intent and entity
classification. City typos are handled again later by TfidfCityMatcher in the actions.
It is written from scratch, without a spell-check library, so the technique stays visible.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Text

import joblib
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from rasa.engine.graph import ExecutionContext, GraphComponent
from rasa.engine.recipes.default_recipe import DefaultV1Recipe
from rasa.engine.storage.resource import Resource
from rasa.engine.storage.storage import ModelStorage
from rasa.shared.constants import INTENT_MESSAGE_PREFIX
from rasa.shared.nlu.training_data.message import Message
from rasa.shared.nlu.training_data.training_data import TrainingData

# Shorter words are left alone: too short for n-grams, and often one edit from another real word.
MIN_WORD_LENGTH = 4
SIMILARITY_THRESHOLD = 0.55
# Minimum similarity for the edit-distance fallback (see _correct_word).
MIN_EDIT_SIMILARITY = 0.3
WORD_PATTERN = re.compile(r"[A-Za-z']+")

# Longer messages are not corrected. The vocabulary is small, so in a long sentence ordinary words get
# rewritten ("lights" -> "flight"). Real answers are short; long text goes through extract_extra_trip_facts.
MAX_CORRECTION_WORDS = 15

# Valid English words are never "corrected"; otherwise words missing from our small vocabulary were snapped
# to similar ones ("planet" -> "plan"). A real typo ("thnak") is not a word, so it is still fixed.
# Word list: Webster's Second International (public domain), lowercase, 3-14 letters.
ENGLISH_WORDS_FILE = Path(__file__).resolve().parent / "english_words.txt"
# The same city list as the actions' TfidfCityMatcher, so a real place name is never "corrected".
CITY_REFERENCE_FILE = Path(__file__).resolve().parent.parent / "data" / "city_reference.json"
# Always valid. "november" was missing from the word list and got "corrected" to "december", which changed real trip dates.
CALENDAR_WORDS = {
    "january", "february", "march", "april", "june", "july", "august", "september", "october", "november", "december", "sept",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "easter", "christmas",
}
_INFLECTION_SUFFIXES = ("s", "es", "ed", "d", "ing", "ly", "er", "ers", "est")
_english_words: Optional[Set[Text]] = None
_city_words: Optional[Set[Text]] = None


def _load_english_words() -> Set[Text]:
    global _english_words
    if _english_words is None:
        try:
            _english_words = set(ENGLISH_WORDS_FILE.read_text().split())
        except OSError:
            # No word list: carry on without it instead of failing to load.
            _english_words = set()
    return _english_words


def _load_city_words() -> Set[Text]:
    global _city_words
    if _city_words is None:
        try:
            import json

            cities = json.loads(CITY_REFERENCE_FILE.read_text())["cities"]
            _city_words = {w.lower() for name in cities for w in name.split()}
        except (OSError, KeyError, ValueError):
            _city_words = set()
    return _city_words


def is_known_city_word(word: Text) -> bool:
    """True for a word in a known city name (city_reference.json).

    A real city missing from our training text ("mumbai") must not be "corrected" into a
    trained one ("dubai"). City typos are handled later, in the actions.
    """
    return word.lower() in _load_city_words()


def is_valid_english(word: Text) -> bool:
    """True for a dictionary word or a simple inflection (plural, -ed, -ing, -ly)."""
    words = _load_english_words()
    w = word.lower()
    if w in words or w in CALENDAR_WORDS:
        return True
    for suffix in _INFLECTION_SUFFIXES:
        if w.endswith(suffix) and len(w) > len(suffix) + 2:
            stem = w[: -len(suffix)]
            if stem in words or stem + "e" in words:
                return True
            # stopped -> stop, running -> run (doubled final consonant)
            if len(stem) > 2 and stem[-1] == stem[-2] and stem[:-1] in words:
                return True
            # happily/easily style (-ily -> -y)
            if suffix == "ly" and stem.endswith("i") and stem[:-1] + "y" in words:
                return True
    return False


def damerau_distance(a: Text, b: Text) -> int:
    """Edit distance where swapping two adjacent letters is one edit ("trian" -> "train")."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[len(a)][len(b)]


@DefaultV1Recipe.register(
    DefaultV1Recipe.ComponentType.MESSAGE_FEATURIZER, is_trainable=True
)
class SpellCorrectionComponent(GraphComponent):
    """Fix likely typos using a vocabulary built from our own NLU training examples.

    A typo can only be corrected towards a word the bot knows, since an unknown word would
    not help classification anyway.
    """

    def __init__(
        self,
        config: Dict[Text, Any],
        model_storage: ModelStorage,
        resource: Resource,
    ) -> None:
        self.config = config
        self.model_storage = model_storage
        self.resource = resource
        self.vocabulary: List[Text] = []
        self.vectorizer: Optional[TfidfVectorizer] = None
        self.matrix = None

    @classmethod
    def create(
        cls,
        config: Dict[Text, Any],
        model_storage: ModelStorage,
        resource: Resource,
        execution_context: ExecutionContext,
    ) -> "SpellCorrectionComponent":
        return cls(config, model_storage, resource)

    @classmethod
    def load(
        cls,
        config: Dict[Text, Any],
        model_storage: ModelStorage,
        resource: Resource,
        execution_context: ExecutionContext,
        **kwargs: Any,
    ) -> "SpellCorrectionComponent":
        component = cls(config, model_storage, resource)
        try:
            with model_storage.read_from(resource) as model_dir:
                data = joblib.load(model_dir / "spell_correction.joblib")
                component.vocabulary = data["vocabulary"]
                component.vectorizer = data["vectorizer"]
                component.matrix = data["matrix"]
        except ValueError:
            # Nothing saved (empty training data): the component does nothing.
            pass
        return component

    @staticmethod
    def _extract_vocabulary(training_data: TrainingData) -> List[Text]:
        words = set(CALENDAR_WORDS)
        for example in training_data.training_examples:
            text = example.get("text") or ""
            for word in WORD_PATTERN.findall(text):
                if len(word) >= MIN_WORD_LENGTH:
                    words.add(word.lower())
        return sorted(words)

    def train(self, training_data: TrainingData) -> Resource:
        self.vocabulary = self._extract_vocabulary(training_data)
        if self.vocabulary:
            # ngram (1, 3): single characters still help when a typo scrambles longer pieces.
            self.vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(1, 3))
            self.matrix = self.vectorizer.fit_transform(self.vocabulary)
        with self.model_storage.write_to(self.resource) as model_dir:
            joblib.dump(
                {
                    "vocabulary": self.vocabulary,
                    "vectorizer": self.vectorizer,
                    "matrix": self.matrix,
                },
                model_dir / "spell_correction.joblib",
            )
        return self.resource

    def _correct_word(self, word: Text) -> Text:
        if not self.vectorizer or len(word) < MIN_WORD_LENGTH:
            return word
        lower = word.lower()
        if "'" in word:
            # Contractions are valid text ("isn't" was "corrected" to "don't").
            return word
        if lower in self.vocabulary or is_valid_english(lower) or is_known_city_word(lower):
            return word
        query_vec = self.vectorizer.transform([lower])
        similarities = cosine_similarity(query_vec, self.matrix)[0]
        best_idx = int(similarities.argmax())
        corrected = None
        if similarities[best_idx] >= SIMILARITY_THRESHOLD:
            corrected = self.vocabulary[best_idx]
        else:
            # Weaker match: accept within 1-2 keystroke edits. The word is not valid English, so a near match is likely a typo.
            max_edits = 1 if len(word) <= 5 else 2
            near = [
                (
                    damerau_distance(lower, self.vocabulary[i]),
                    # Tie-break: the same letters mean a swap slip ("wnat" -> "want", not "what").
                    0 if sorted(lower) == sorted(self.vocabulary[i]) else 1,
                    -similarities[i],
                    i,
                )
                for i in similarities.argsort()[::-1][:15]
                if similarities[i] >= MIN_EDIT_SIMILARITY
            ]
            near = [n for n in near if n[0] <= max_edits]
            if near:
                corrected = self.vocabulary[min(near)[3]]
        if corrected is not None:
            # Keep the capital letter: city names are shown with one.
            if word[:1].isupper():
                corrected = corrected[:1].upper() + corrected[1:]
            return corrected
        return word

    def _correct_text(self, text: Text) -> Text:
        if not text or not self.vectorizer:
            return text
        return WORD_PATTERN.sub(lambda m: self._correct_word(m.group(0)), text)

    def process(self, messages: List[Message]) -> List[Message]:
        for message in messages:
            original = message.get("text")
            if original is not None and not original.strip():
                # Empty input made DIET raise an error and the user got no reply.
                # A lone "?" is handled like any other unclear message.
                message.set("text", "?", add_to_output=True)
                continue
            if not original or original.startswith(INTENT_MESSAGE_PREFIX):
                # Payloads like "/greet" are identifiers, not typed text. Correcting them
                # breaks buttons ("/greet" -> "/green").
                continue
            if "@" in original:
                # An email must stay exact: "gmail" was "corrected" to "email", so the advisor got
                # an address that does not exist. An "@" is a simple, reliable signal.
                continue
            if len(original.split()) > MAX_CORRECTION_WORDS:
                # See MAX_CORRECTION_WORDS.
                continue
            corrected = self._correct_text(original)
            if corrected != original:
                message.set("text", corrected, add_to_output=True)
        return messages

    def process_training_data(self, training_data: TrainingData) -> TrainingData:
        # Nothing to do: our training examples are spelled correctly. Only real user input is corrected.
        return training_data

"""Fails if any held-out test utterance also appears in the training data,
so reported NLU accuracy can't be inflated by evaluating on memorised text."""
import re
import sys

import yaml

normalise = lambda t: re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t).strip().lower()


def examples(path):
    data = yaml.safe_load(open(path))
    for block in data["nlu"]:
        if "intent" in block:
            for line in block["examples"].strip().split("\n"):
                yield block["intent"], normalise(line[2:])


train = {text for _, text in examples("data/nlu.yml")}
test = list(examples("tests/test_nlu.yml")) + list(examples("tests/test_nlu_new_topics.yml"))
overlap = [(i, t) for i, t in test if t in train]
print(f"{len(test)} test examples, {len(overlap)} overlap with training")
for item in overlap:
    print("  overlap:", item)
sys.exit(1 if overlap else 0)

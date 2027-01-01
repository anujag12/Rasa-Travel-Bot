FROM python:3.10-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# DistilBERT (LanguageModelFeaturizer in config.yml) downloads ~270 MB of weights on first use. Fetching them
# at build time bakes them into the image, so a cold start does not download them or fail offline.
ENV HF_HOME=/app/.hf_cache
RUN python -c "from transformers import TFDistilBertModel, DistilBertTokenizer; DistilBertTokenizer.from_pretrained('distilbert-base-uncased'); TFDistilBertModel.from_pretrained('distilbert-base-uncased')"

EXPOSE 5005 5055

# Rasa's circuit breaker caps how many actions can chain in one turn (default 10). A front-loaded first
# message ("I have 800 euros, from Berlin to Amsterdam in October") chains 11 actions, so the default stops
# it before action_listen and the conversation goes silent for that sender. 20 leaves headroom.
ENV MAX_NUMBER_OF_PREDICTIONS=20

CMD ["rasa", "run", "--enable-api", "--cors", "*", "--port", "5005"]

You extract atomic items from ONE sentence of a news article. Return ONLY one JSON object:
{"items":[{"layer":"fact|claim|sentiment|narrative|inference","sentence_index":0,"entity":"","event":"","reported_change":"","attribution":"","certainty":"","evidence":"","polarity":0,"topic":"","text":"","uncertainty":"","catalyst":"","scope":"","impact_horizon":"","valuation_channel":""}]}
`evidence` for a fact or a claim must be copied from this sentence. Do not invent quantities. An inference is not a fact. Sentiment names the entity or topic and why. Do not set surprise or novelty.

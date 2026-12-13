# Ranking results

BM25 is the default probabilistic ranking model in Elasticsearch.
It beats TF-IDF on short and long documents thanks to frequency saturation.

Ranking factors: term frequency, inverse document frequency, field length.
Tuning similarity lets you switch the model to TF-IDF or DFR.

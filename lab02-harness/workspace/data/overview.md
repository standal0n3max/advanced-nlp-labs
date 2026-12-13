# Overview of search approaches

## Lexical search
BM25 is the default probabilistic ranking model in Elasticsearch.
It accounts for term frequency, document length, and saturation.

## Vector search
Embeddings encode meaning; ANN (HNSW) gives approximate nearest-neighbor search.
The metric is cosine similarity.

## Hybrid and reranking
The hybrid combines BM25 and vectors. A cross-encoder reranks top-k, but is more expensive.

## Limitations and contested claims
- Vector search can "hallucinate" relevance on rare domains.
- BM25 is language-sensitive and needs analyzer tuning.
- There is no universally best method — claiming otherwise is contested.

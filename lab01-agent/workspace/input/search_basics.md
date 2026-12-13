# Search basics

Full-text search matches a user query against document content.
Key concepts: inverted index, tokenization, stemming, ranking.

The inverted index stores a mapping from term -> list of documents and positions.
It is the core of any search engine: Elasticsearch, Lucene, Solr.

BM25 ranking accounts for term frequency, document length, and saturation.
The higher the score, the more relevant the document is to the query.

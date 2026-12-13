# Indexes in Elasticsearch

An index is a logical store of documents, split into shards.
Mapping defines field types: text is analyzed, keyword is stored as is.

Use keyword for exact search by identifiers.
Use text with an analyzer for full-text search.
An alias lets you switch physical indexes without changing the client.

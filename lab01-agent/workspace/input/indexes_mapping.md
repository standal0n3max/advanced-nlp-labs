# Mapping and analyzers

An analyzer consists of character filters, a tokenizer, and token filters.
The standard analyzer splits text on whitespace and lowercases it.

An explicit mapping prevents the dynamic creation of wrong field types.
The indexed_at field has type date, excerpt_id is keyword for exact matching.

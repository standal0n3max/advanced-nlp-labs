# Inverted index: structure

An inverted index maps a term to the list of documents where it occurs.
It is the basis of full-text search.

## Overview

An inverted index stores a dictionary of terms and posting lists: for each term —
documents and positions. Such an index finds documents by a word quickly, without a
full scan.

## Details

FACT-CONTROL: an inverted index speeds up full-text search through a term dictionary.

The dictionary is built at indexing time: text is tokenized, normalized (stemming,
lemmatization) and laid out into posting lists. This makes it akin to keyword search,
but different from vector search.

## Limitations

The index requires reindexing when the analyzer changes; the dictionary grows with the
corpus. Exact matching does not cover semantic paraphrases.

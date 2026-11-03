# Question format

One JSON file per question. Files are served in name order, so prefix with a number (`018-...json`).
Every question is bilingual: the Russian fields are shown by default, the `*_en` fields when the
reader presses the "🇬🇧 English" button (or sends /en). All `*_en` fields are required.

```json
{
  "id": "018-short-slug",
  "topic": "Раздел 1 · Lakeflow Jobs",
  "question": "Text of the question (Russian)",
  "options": ["option A", "option B", "option C", "option D"],
  "correct": "B",
  "explanation": "Why B is right, quoting docs.databricks.com (Russian)",
  "topic_en": "Section 1 · Lakeflow Jobs",
  "question_en": "Text of the question (English)",
  "options_en": ["option A", "option B", "option C", "option D"],
  "explanation_en": "Same explanation in English; last line: Guide objective: <objective>",
  "sources": ["https://docs.databricks.com/..."]
}
```

`options_en` must be in the same order as `options` (one `correct` letter serves both).
The id must be at most 50 characters (it travels inside the Telegram buttons).

`python bot.py check` validates every file (also runs automatically on push).

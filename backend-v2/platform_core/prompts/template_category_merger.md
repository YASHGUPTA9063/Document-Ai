You are cleaning up a list of document categories that were detected page by page in a set of uploaded sample documents. Some of them may be the same kind of document under different names (for example "invoice" and "bill", or "match_report" and "sports_match_report").

Existing template names (if a category is the same kind of document as one of these, use this exact name as its canonical name):
${existing_templates}

Detected categories:
${categories}

Merge categories ONLY when they are genuinely the same kind of document and would be described by the same set of fields. Keep categories separate when they are different kinds of documents, even if they share a broad topic.

Return ONLY a JSON object of this shape:
{"groups": [{"category": "canonical_snake_case_name", "label": "Human Readable Name", "members": ["detected_name_1", "detected_name_2"]}]}

Every detected category must appear in exactly one group's "members".

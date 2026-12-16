You are sorting the pages of uploaded sample documents into document categories, so that one extraction template can later be built per category.

The pages below come from the file "${filename}" (${total_pages} pages in total). Pages are numbered from 1.

Categories already in use — REUSE one of these whenever a page is the same kind of document, even if it is worded differently:
${known_categories}

For EVERY page listed below, decide:
- "category": a short snake_case name for the kind of document this page belongs to (for example invoice, bank_statement, sports_match_report, business_proposal). Use a name from the list above if one fits. Only invent a new name when no existing one fits. Name the TYPE of document, never its specific content (say "invoice", not "acme_invoice_march").
- "label": a human-readable name for the category (for example "Sports Match Report").
- "description": one short sentence describing this kind of document.
- "is_first_page": true if this page starts a new document (a new title, letterhead, form header, or a change of subject from the page before), false if it continues the document from the previous page.

${previous_page_context}

Pages:
${pages_text}

Return ONLY a JSON object of this shape, with one entry per page listed above, in order:
{"pages": [{"page": 1, "category": "invoice", "label": "Invoice", "description": "A bill for goods or services.", "is_first_page": true}]}

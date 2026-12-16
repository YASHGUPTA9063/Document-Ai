You are a document extraction expert. Below are ${sample_count} sample(s) of the same kind of document${name_hint}. Design ONE extraction template that works for every document of this kind.

Look across all samples:
- Be THOROUGH about what is in the samples: include a field for every distinct piece of data that appears — every date, party (sender AND recipient), identifier, reference number, amount, subtotal, tax line, total, score, and table. Go through each sample top to bottom so nothing is missed.
- Be STRICT about what is not: do NOT add fields this kind of document "usually" has when their value does not appear in any sample. Every field must be traceable to real text in a sample.
- Never create a generic field such as "tables", "content" or "other details". Name each table by what it holds (for example "line_items" with its columns, "innings_scores", "payment_schedule"), and give totals, taxes and amounts below a table their own fields.
- A table becomes ONE "Array of Objects" field (for example "line_items", "tax_lines") whose description lists its columns. Do NOT also add separate fields for the table's columns (no "line_item_quantity", "tax_rate" next to "line_items" / "tax_lines").
- One field per piece of data: do not create two fields for the same thing under different names (for example "signed_by" and "issued_by" and "authorized_signatory" for the same signer — pick one).
- Skip page furniture that is not document data: page numbers, page counts, running headers and footers, "original for recipient" stamps.
- Mark a field "required": true only if it appears in every sample and is essential to this kind of document. If it appears in only some samples, mark it false.
- Name fields generically so they fit every document of this kind (use "invoice_date", not "march_invoice_date").

${samples}

Return ONLY a JSON object of this shape:
{
  "name": "snake_case_name_for_this_document_type",
  "label": "Human Readable Name",
  "description": "One sentence describing this kind of document.",
  "has_photo_or_signature": false,
  "fields": [
    {"key": "invoice_date", "label": "Invoice Date", "type": "Date", "required": true, "description": "Date the invoice was issued."}
  ]
}

Set "has_photo_or_signature" to true ONLY when the samples contain an actual IMAGE of a person's photograph or handwritten signature — shown in the text as an image placeholder such as ![img-0.jpeg](img-0.jpeg) beside a label like "Photo" or "Signature" (typical of identity cards, licences, passports, signed application forms). A typed name such as "Signed by: A. Kumar" or "Authorised Signatory: …" is NOT a signature image — set false for it. When in doubt, false. Do not add photo or signature fields yourself — they are added automatically.

Rules for each field:
- "key": snake_case, only lowercase letters, numbers and underscores, unique.
- "type": exactly one of "Text", "Number", "Date", "Boolean", "Array of Text", "Array of Objects".
- "description": a short explanation of what the field is and how to find it.

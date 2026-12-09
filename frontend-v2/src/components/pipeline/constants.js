// Shared vocabulary for the Pipeline Builder canvas and inspector.

// Node kind is derived from the plan (rules only / AI only / both) — never chosen.
export const KIND = {
  no_ai:  { label: 'No AI',  color: '#0d9488', soft: 'rgba(13,148,136,0.10)', ring: 'rgba(13,148,136,0.35)', hint: 'Rules only — instant and free' },
  ai:     { label: 'AI',     color: '#7c3aed', soft: 'rgba(124,58,237,0.10)', ring: 'rgba(124,58,237,0.35)', hint: 'Model judgment' },
  hybrid: { label: 'Hybrid', color: '#db2777', soft: 'rgba(219,39,119,0.10)', ring: 'rgba(219,39,119,0.35)', hint: 'Rules first, AI only when needed' },
};

export const ON_FAIL = {
  flag:   { label: 'Flag and continue',   short: 'Flag',   color: 'var(--info)',   soft: 'var(--info-dim)' },
  review: { label: 'Send to human review', short: 'Review', color: 'var(--warn)',   soft: 'var(--warn-dim)' },
  reject: { label: 'Reject the document',  short: 'Reject', color: 'var(--danger)', soft: 'var(--danger-dim)' },
};

// A validation rule's severity — the same three outcomes as a custom step's
// "on fail", worded for a rule inside the Validation step.
export const SEVERITY = {
  flag:   { label: 'Warning only',          short: 'Warning', color: 'var(--info)',   soft: 'var(--info-dim)' },
  review: { label: 'Send to human review',  short: 'Review',  color: 'var(--warn)',   soft: 'var(--warn-dim)' },
  reject: { label: 'Reject the document',   short: 'Reject',  color: 'var(--danger)', soft: 'var(--danger-dim)' },
};

// ─── Built-in step models (same rules as Settings → Pipeline & Models) ───
// Only Mistral's own families come back from the backend: 'llm' and 'ocr'.
export function stepModels(models, needs) {
  return (models || []).filter((m) => m.family === 'llm' && (needs || []).every((cap) => m.capabilities?.[cap]));
}
export function ocrModels(models) {
  return (models || []).filter((m) => m.family === 'ocr');
}
export function findModel(models, id) {
  if (!id) return null;
  return (models || []).find((m) => m.id === id || (m.aliases || []).includes(id)) || null;
}

// What the built-in Validation step already checks on every document, before
// any customer rule (activities/validator.py). Shown so customers know what
// their own rules add to.
export const BUILT_IN_VALIDATION_CHECKS = [
  { title: 'Required fields', how: 'Code', text: 'Every field marked Required in Templates must have a value.' },
  { title: 'Schema and logic', how: 'AI', text: 'The Validator agent checks the fields against the template: dates in a sensible order (expiry not before issue), amount in words equal to the amount in figures, and obvious OCR or format mistakes, which it corrects.' },
  { title: 'Optional fields', how: 'Code', text: 'Fields not marked Required are never reported as missing.' },
  { title: 'Confidence score', how: 'Code', text: 'A weighted score from each field\'s confidence and its Templates weight; below 80% it is flagged.' },
  { title: 'Outcome', how: '', text: 'Any issue found here sends the document to human review.' },
];

// One-click starting points for the customer's own rules. The builder maps the
// wording onto the document's real field names.
export const EXAMPLE_RULES = [
  { name: 'ID not expired', description: 'The expiry date must be after today.', on_fail: 'reject' },
  { name: 'Dates in order', description: 'The expiry date must be after the issue date.', on_fail: 'review' },
  { name: 'Adult applicant', description: 'The applicant must be at least 18 years old, from the date of birth.', on_fail: 'review' },
  { name: 'PAN format', description: 'The PAN number must be 5 capital letters, 4 digits and 1 capital letter, like ABCDE1234F.', on_fail: 'reject' },
  { name: 'Invoice total adds up', description: 'The total amount must equal the subtotal plus the tax.', on_fail: 'review' },
  { name: 'Address looks real', description: 'The address should look like a real Indian postal address with a 6-digit PIN code.', on_fail: 'flag' },
];

export const REASONING = [
  { value: '', label: 'Default' },
  { value: 'none', label: 'None' },
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
];

export const READS_LABEL = {
  doc_type: 'Document type',
  image: 'Page image',
  fields: 'Extracted fields',
  validation: 'Validation result',
};

export function kindOf(node) {
  const rules = node?.plan?.rules?.length || 0;
  const ai = node?.plan?.ai_checks?.length || 0;
  if (rules && ai) return 'hybrid';
  return ai ? 'ai' : 'no_ai';
}

export function newNodeId() {
  return `node_${Math.random().toString(36).slice(2, 12)}`;
}

export function newRuleId() {
  return `vrule_${Math.random().toString(36).slice(2, 12)}`;
}

/** A new customer validation rule — a node whose zone is "validation". */
export function blankValidationRule() {
  return {
    id: newRuleId(),
    name: 'New validation rule',
    description: '',
    zone: 'validation',
    enabled: true,
    applies_to: [],
    on_fail: 'review',
    model_class: 'auto',
    model: '',
    reasoning_effort: '',
    built_from: '',
    plan: { rules: [], ai_checks: [], summary: '' },
  };
}

/** True when the rule's description changed after its plan was built. */
export function isStale(rule) {
  const hasPlan = (rule?.plan?.rules?.length || 0) + (rule?.plan?.ai_checks?.length || 0) > 0;
  return hasPlan && Boolean(rule.built_from) && rule.built_from.trim() !== (rule.description || '').trim();
}

export function blankNode(zone) {
  return {
    id: newNodeId(),
    name: 'New step',
    description: '',
    zone,
    enabled: true,
    applies_to: [],
    on_fail: 'review',
    model_class: 'auto',
    model: '',
    reasoning_effort: '',
    plan: { rules: [], ai_checks: [], summary: '' },
  };
}

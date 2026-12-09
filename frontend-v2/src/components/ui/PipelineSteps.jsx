import { useEffect, useState } from 'react';
import { Check, Cpu, Tag, FileSearch, CheckCircle, UserCheck, Package, Shield, Wand2, Scissors, ListChecks, Sparkles, X, AlertTriangle, Flag, MinusCircle, Plus } from 'lucide-react';
import { useApp } from '../../store/AppStore';
import { STATUS_PHASE, TERMINAL_PHASE } from '../../store/documentStatus';
import { getDocumentPipeline, getCustomChecks } from '../../api/client';

// Every step carries a `phase` — its position in the backend pipeline, fixed
// regardless of which steps are on screen. Optional steps name the feature flag
// that switches them on; with the flag off the step is dropped entirely and the
// remaining phases still order correctly, so nothing has to be renumbered.
// `pipelineKey` is the step's name in Settings → Pipeline & Models; a step the
// document was submitted with switched off is left out of its pipeline view.
const ALL_STEPS = [
  { key: 'intake',     phase: 1,  label: 'Ingestion',      icon: Package,     pipelineKey: 'ingestion' },
  { key: 'split',      phase: 2,  label: 'Packet Split',   icon: Scissors,    pipelineKey: 'splitting', feature: 'doc_splitting' },
  { key: 'pre_val',    phase: 3,  label: 'Quality Check',  icon: Shield,      pipelineKey: 'quality_check' },
  { key: 'preprocess', phase: 4,  label: 'Pre Processing', icon: Wand2,       pipelineKey: 'preprocessing' },
  { key: 'classify',   phase: 5,  label: 'Classification', icon: Tag,         pipelineKey: 'classification' },
  { key: 'checklist',  phase: 6,  label: 'Checklist',      icon: ListChecks,  pipelineKey: 'checklist', feature: 'doc_checklist' },
  { key: 'extract',    phase: 7,  label: 'Extraction',     icon: FileSearch,  pipelineKey: 'extraction' },
  { key: 'validate',   phase: 8,  label: 'Validation',     icon: CheckCircle, pipelineKey: 'validation' },
  { key: 'review',     phase: 9,  label: 'Human Review',   icon: UserCheck,   pipelineKey: 'human_review' },
  { key: 'output',     phase: 10, label: 'Output',         icon: Cpu,         pipelineKey: 'output' },
];

// A document's step map (and the custom steps frozen into its run) never
// changes after upload, so one fetch per document.
const pipelineCache = new Map();

function useDocumentPipeline(documentId) {
  // Read from the cache; the effect only fetches what is missing and bumps a
  // counter to re-render once it lands.
  const [, setLoaded] = useState(0);
  useEffect(() => {
    if (!documentId || pipelineCache.has(documentId)) return undefined;
    let active = true;
    getDocumentPipeline(documentId)
      .then((data) => {
        pipelineCache.set(documentId, {
          steps: data?.steps ?? null,
          custom: Array.isArray(data?.custom_steps) ? data.custom_steps : [],
          rules: Array.isArray(data?.validation_rules) ? data.validation_rules : [],
        });
        if (active) setLoaded((n) => n + 1);
      })
      .catch(() => { /* unknown → show every built-in step, as before */ });
    return () => { active = false; };
  }, [documentId]);
  return documentId ? (pipelineCache.get(documentId) ?? null) : null;
}

// Custom-step results change while the document runs, so they are re-read
// whenever the document's status moves on (and on a slow timer while it sits).
const resultsCache = new Map();

function useCustomResults(documentId, status, hasCustom) {
  const [, setLoaded] = useState(0);
  useEffect(() => {
    if (!documentId || !hasCustom) return undefined;
    let active = true;
    const load = () => getCustomChecks(documentId)
      .then((data) => {
        const byId = {};
        (data?.zones || []).forEach((z) => (z.results || []).forEach((r) => { byId[r.id] = r; }));
        resultsCache.set(documentId, byId);
        if (active) setLoaded((n) => n + 1);
      })
      .catch(() => { /* no results yet */ });
    load();
    // Finished documents have nothing more to report — one read is enough.
    const phase = STATUS_PHASE[status] ?? 0;
    const settled = phase >= TERMINAL_PHASE || phase < 0;
    const timer = settled ? null : setInterval(load, 4000);
    return () => { active = false; if (timer) clearInterval(timer); };
  }, [documentId, status, hasCustom]);
  return documentId ? (resultsCache.get(documentId) || {}) : {};
}

// Where each custom slot sits among the built-in phases: after classification
// (and the checklist / fraud check that share its phase), after extraction,
// and just before human review.
const ZONE_PHASE = { after_classification: 6.5, after_extraction: 7.5, before_review: 8.5 };

const KIND_LABEL = { no_ai: 'No AI', ai: 'AI', hybrid: 'Hybrid' };

// A custom step's own outcome, once it has run.
function resultState(result, onFail) {
  if (!result) return null;
  if (result.status === 'pass') return 'done';
  if (result.status === 'skipped') return 'skipped';
  if (result.status === 'error') return 'warn';
  if (result.status === 'fail') {
    if (onFail === 'reject') return 'error';
    if (onFail === 'flag') return 'flag';
    return 'warn';
  }
  return null;
}

const STATE_ICON = { done: Check, error: X, warn: AlertTriangle, flag: Flag, skipped: MinusCircle };

// The customer's validation rules sit on top of the Validation step: a box
// above it, joined by an arrow pointing up. Its height is fixed per document so
// every other step can be pushed down by the same amount and the rail stays
// on one line.
const MAX_RULE_ROWS = 3;
function rulesBoxHeight(count) {
  if (!count) return 0;
  const rows = Math.min(count, MAX_RULE_ROWS);
  return 26 + rows * 21 + (count > MAX_RULE_ROWS ? 16 : 0) + 10 + 22; // header + rows + "more" + padding + arrow
}

function RulesStack({ rules, results, passed }) {
  const shown = rules.slice(0, MAX_RULE_ROWS);
  const more = rules.length - shown.length;
  return (
    <div className="vr-stack">
      <div className="vr-box">
        <div className="vr-head"><Plus size={10} /> {rules.length} validation rule{rules.length > 1 ? 's' : ''}</div>
        {shown.map((r) => {
          const own = resultState(results[r.id], r.on_fail);
          const state = own || (passed ? 'done' : '');
          const StateIcon = STATE_ICON[state] || (r.kind === 'no_ai' ? ListChecks : Sparkles);
          const title = [r.name, `Validation rule · ${KIND_LABEL[r.kind] || 'Custom'}`, STATE_TITLE[state], results[r.id]?.reason]
            .filter(Boolean).join('\n');
          return (
            <div key={r.id} className={`vr-rule kind-${r.kind || 'no_ai'} ${state}`} title={title}>
              <StateIcon size={11} />
              <span className="vr-name">{r.name || 'Rule'}</span>
              <span className="vr-kind">{KIND_LABEL[r.kind] || 'AI'}</span>
            </div>
          );
        })}
        {more > 0 && <div className="vr-more">+{more} more</div>}
      </div>
      <svg className="vr-arrow" width="12" height="22" viewBox="0 0 12 22" aria-hidden="true">
        <line x1="6" y1="22" x2="6" y2="6" />
        <path d="M1.5 8 L6 1 L10.5 8 Z" />
      </svg>
    </div>
  );
}

const STATE_TITLE = {
  done: 'Passed',
  error: 'Failed — document rejected',
  warn: 'Failed — sent to human review',
  flag: 'Failed — flagged, carried on',
  skipped: 'Skipped for this document type',
};

/**
 * The live pipeline for one document. Optional stages the deployment has
 * switched off are not rendered at all — a step the workflow will never run
 * has no business sitting greyed out in the pipeline. Custom steps from the
 * Pipeline Builder are drawn in the slot where they run.
 */
export function PipelineSteps({ status, documentId }) {
  const { features } = useApp();
  const pipeline = useDocumentPipeline(documentId);
  const enabled = pipeline?.steps ?? null;
  const custom = pipeline?.custom ?? [];
  const rules = pipeline?.rules ?? [];
  const results = useCustomResults(documentId, status, custom.length > 0 || rules.length > 0);

  // Hidden: deployment-level features that are off, and steps switched off
  // for this document (unknown / older documents show every step). Validation
  // stays when the document has validation rules: they run even with the
  // built-in validator switched off.
  const builtIn = ALL_STEPS.filter((s) => (
    (!s.feature || features[s.feature]) &&
    (!enabled || enabled[s.pipelineKey] !== false || (s.key === 'validate' && rules.length > 0))
  ));
  const customSteps = custom
    .filter((c) => ZONE_PHASE[c.zone] !== undefined)
    .map((c) => ({
      key: `custom-${c.id}`,
      phase: ZONE_PHASE[c.zone],
      label: c.name || 'Custom step',
      icon: c.kind === 'no_ai' ? ListChecks : Sparkles,
      custom: c,
    }));
  // Array.prototype.sort is stable, so steps sharing a slot keep canvas order.
  const steps = [...builtIn, ...customSteps].sort((a, b) => a.phase - b.phase);

  const activePhase = STATUS_PHASE[status] ?? 0;
  const done = activePhase >= TERMINAL_PHASE;

  // The running step is the last visible built-in step the document has
  // reached. Picking the *last* at or below the phase — rather than an exact
  // match — is what keeps a status whose own step is hidden (a fraud check
  // with the checklist switched off, say) showing progress on the step before
  // it. Custom steps report their own outcome, so they never count as running.
  const runningIdx = done
    ? -1
    : steps.reduce((found, s, i) => (!s.custom && s.phase <= activePhase ? i : found), -1);

  const rulesH = rulesBoxHeight(rules.length);

  return (
    <div className={`pipeline ${rulesH ? 'with-rules' : ''}`} style={rulesH ? { '--rules-h': `${rulesH}px` } : undefined}>
      {steps.map(({ key, label, icon: Icon, custom: c }, idx) => {
        if (c) {
          const own = resultState(results[c.id], c.on_fail);
          // Before its result lands, a custom step the run has already passed
          // reads as done; one still ahead stays neutral.
          const state = own || ((done || (runningIdx >= 0 && idx < runningIdx)) ? 'done' : '');
          const StateIcon = STATE_ICON[state];
          const kindLabel = KIND_LABEL[c.kind] || 'Custom';
          const title = [label, `Custom step · ${kindLabel}`, STATE_TITLE[state], results[c.id]?.reason]
            .filter(Boolean).join('\n');
          return (
            <div key={key} className={`pipeline-step custom kind-${c.kind || 'no_ai'} ${state}`} title={title}>
              <div className="step-circle">
                {StateIcon ? <StateIcon size={15} /> : <Icon size={15} />}
              </div>
              <div className="step-label">{label}</div>
              <div className="step-tag">Custom · {kindLabel}</div>
            </div>
          );
        }
        const state = done || idx < runningIdx ? 'done' : idx === runningIdx ? 'running' : '';
        const showRules = key === 'validate' && rules.length > 0;
        return (
          <div key={key} className={`pipeline-step ${state} ${showRules ? 'has-rules' : ''}`}>
            {showRules && <RulesStack rules={rules} results={results} passed={done || idx < runningIdx} />}
            <div className="step-circle">
              {state === 'done' ? (
                <Check size={15} />
              ) : (
                <Icon size={15} />
              )}
            </div>
            <div className="step-label">{label}</div>
          </div>
        );
      })}
    </div>
  );
}

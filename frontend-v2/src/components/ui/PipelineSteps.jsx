import { useEffect, useState } from 'react';
import { Check, Cpu, Tag, FileSearch, CheckCircle, UserCheck, Package, Shield, Wand2, Scissors, ListChecks } from 'lucide-react';
import { useApp } from '../../store/AppStore';
import { STATUS_PHASE, TERMINAL_PHASE } from '../../store/documentStatus';
import { getDocumentPipeline } from '../../api/client';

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

// A document's step map never changes after upload, so one fetch per document.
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
        pipelineCache.set(documentId, data?.steps ?? null);
        if (active) setLoaded((n) => n + 1);
      })
      .catch(() => { /* unknown → show every step, as before */ });
    return () => { active = false; };
  }, [documentId]);
  return documentId ? (pipelineCache.get(documentId) ?? null) : null;
}

/**
 * The live pipeline for one document. Optional stages the deployment has
 * switched off are not rendered at all — a step the workflow will never run
 * has no business sitting greyed out in the pipeline.
 */
export function PipelineSteps({ status, documentId }) {
  const { features } = useApp();
  const enabled = useDocumentPipeline(documentId);
  // Hidden: deployment-level features that are off, and steps switched off
  // for this document (unknown / older documents show every step).
  const steps = ALL_STEPS.filter((s) => (
    (!s.feature || features[s.feature]) &&
    (!enabled || enabled[s.pipelineKey] !== false)
  ));

  const activePhase = STATUS_PHASE[status] ?? 0;
  const done = activePhase >= TERMINAL_PHASE;

  // The running step is the last visible one the document has reached. Picking
  // the *last* at or below the phase — rather than an exact match — is what
  // keeps a status whose own step is hidden (a fraud check with the checklist
  // switched off, say) showing progress on the step before it.
  const runningIdx = done
    ? -1
    : steps.reduce((found, s, i) => (s.phase <= activePhase ? i : found), -1);

  return (
    <div className="pipeline">
      {steps.map(({ key, label, icon: Icon }, idx) => {
        const state = done || idx < runningIdx ? 'done' : idx === runningIdx ? 'running' : '';
        return (
          <div key={key} className={`pipeline-step ${state}`}>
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

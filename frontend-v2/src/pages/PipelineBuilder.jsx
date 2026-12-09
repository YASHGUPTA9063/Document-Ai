import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Workflow, Plus, GripVertical, Lock, Save, RotateCcw, Loader2, Sparkles, ListChecks, Cpu,
  Package, Scissors, Shield, Wand2, Tag, ShieldAlert, FileSearch, CheckCircle, Fingerprint,
  UserCheck, Database, Image as ImageIcon, Layers, AlertTriangle, ArrowRight, Settings2,
} from 'lucide-react';
import { useApp } from '../store/AppStore';
import {
  getPipelineSettings, savePipelineSettings, getPipelineCatalog, getNodesMeta, validateNodes, listDocuments, compileNode,
} from '../api/client';
import { NodeInspector } from '../components/pipeline/NodeInspector';
import {
  KIND, ON_FAIL, READS_LABEL, REASONING, SEVERITY, BUILT_IN_VALIDATION_CHECKS, EXAMPLE_RULES,
  blankNode, blankValidationRule, findModel, isStale, kindOf, ocrModels, stepModels,
} from '../components/pipeline/constants';

const STEP_ICON = {
  ingestion: Package, splitting: Scissors, quality_check: Shield, preprocessing: Wand2,
  classification: Tag, checklist: ListChecks, fraud_check: ShieldAlert, extraction: FileSearch,
  validation: CheckCircle, auto_verify: Fingerprint, human_review: UserCheck, output: Database,
};
const READS_ICON = { doc_type: Tag, image: ImageIcon, fields: Layers, validation: CheckCircle };

function Arrow({ muted }) {
  return (
    <div className={`pb-arrow ${muted ? 'is-muted' : ''}`} aria-hidden="true">
      <svg width="14" height="34" viewBox="0 0 14 34">
        <line className="pb-arrow-line" x1="7" y1="0" x2="7" y2="26" />
        <line className="pb-arrow-flow" x1="7" y1="0" x2="7" y2="26" />
        <path className="pb-arrow-head" d="M1.5 24 L7 32 L12.5 24 Z" />
      </svg>
    </div>
  );
}

function Switch({ on, onClick, disabled, label }) {
  return (
    <button
      type="button" role="switch" aria-checked={on} aria-label={label} aria-disabled={disabled}
      className={`pb-switch ${on ? 'on' : ''}`}
      onClick={(e) => { e.stopPropagation(); if (!disabled) onClick(); }}
    ><span /></button>
  );
}

function StepNode({ step, enabled, agentModel, selected, onSelect, ruleCount = 0, ruleProblem = false }) {
  const Icon = STEP_ICON[step.key] || Workflow;
  const off = !enabled;
  return (
    <button type="button" className={`pb-step ${off ? 'is-off' : ''} ${selected ? 'is-selected' : ''}`} onClick={onSelect}>
      <span className="pb-step-icon"><Icon size={18} /></span>
      <span style={{ flex: 1, minWidth: 0 }}>
        <span className="pb-step-name" style={{ display: 'block' }}>{step.label}</span>
        <span className="pb-step-sub">
          {step.locked
            ? <span className="pb-tag"><Lock size={9} /> Required</span>
            : <span className="pb-tag" style={off ? {} : { color: 'var(--success)', borderColor: 'var(--success-border)', background: 'var(--success-dim)' }}>{off ? 'Skipped' : 'On'}</span>}
          {step.kyc_only && <span className="pb-tag">KYC only</span>}
          {agentModel && !off && <span className="pb-tag"><Cpu size={9} /> {agentModel}</span>}
          {!step.agent_env && <span className="pb-tag">No AI</span>}
          {ruleCount > 0 && <span className="pb-tag" style={{ color: 'var(--accent)' }}><ListChecks size={9} /> {ruleCount} custom rule{ruleCount > 1 ? 's' : ''}</span>}
          {ruleProblem && <AlertTriangle size={12} color="var(--danger)" />}
        </span>
      </span>
    </button>
  );
}

function CustomNode({ node, selected, problem, dragging, onSelect, onToggle, onDragStart, onDragEnd, onDragOver }) {
  const kind = kindOf(node);
  const k = KIND[kind];
  const rules = node.plan?.rules?.length || 0;
  const ai = node.plan?.ai_checks?.length || 0;
  const fail = ON_FAIL[node.on_fail] || ON_FAIL.review;
  const Icon = kind === 'no_ai' ? ListChecks : kind === 'ai' ? Sparkles : Cpu;
  return (
    <div
      className={`pb-node ${selected ? 'is-selected' : ''} ${dragging ? 'is-dragging' : ''} ${node.enabled ? '' : 'is-disabled'} ${problem ? 'has-problem' : ''}`}
      style={{ '--kind': k.color, '--kind-soft': k.soft, '--kind-ring': k.ring }}
      draggable onDragStart={onDragStart} onDragEnd={onDragEnd} onDragOver={onDragOver}
      onClick={onSelect} role="button" tabIndex={0}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(); } }}
    >
      <span className="pb-grip" title="Drag to reorder"><GripVertical size={15} /></span>
      <span className="pb-node-icon"><Icon size={16} /></span>
      <div className="pb-node-main">
        <div className="pb-node-name">
          {node.name || 'Untitled step'}
          {problem && <AlertTriangle size={13} color="var(--danger)" />}
        </div>
        <div className="pb-node-desc">{node.plan?.summary || node.description || 'Describe what this step checks'}</div>
        <div className="pb-node-tags">
          <span className="pb-kind-tag">{k.label}</span>
          {rules > 0 && <span className="pb-tag">{rules} rule{rules > 1 ? 's' : ''}</span>}
          {ai > 0 && <span className="pb-tag">{ai} AI check{ai > 1 ? 's' : ''}</span>}
          {ai > 0 && <span className="pb-tag"><Cpu size={9} /> {node.model || node.model_class || 'auto'}</span>}
          <span className="pb-tag" style={{ color: fail.color, background: fail.soft, borderColor: 'transparent' }}>On fail: {fail.short}</span>
          {(node.applies_to || []).length > 0 && <span className="pb-tag">{node.applies_to.length} doc type{node.applies_to.length > 1 ? 's' : ''}</span>}
        </div>
      </div>
      <Switch on={node.enabled} onClick={onToggle} label={node.enabled ? 'Switch step off' : 'Switch step on'} />
    </div>
  );
}

function Slot({ zone, nodes, ctx }) {
  const { selected, problems, dragId, dropTarget, setDropTarget, onDrop, onAdd, select, toggle, startDrag, endDrag, limitReached } = ctx;
  const over = dropTarget?.zone === zone.key;
  const indexFor = (e, i) => {
    const r = e.currentTarget.getBoundingClientRect();
    return e.clientY < r.top + r.height / 2 ? i : i + 1;
  };
  return (
    <div
      className={`pb-slot ${over ? 'is-over' : ''}`}
      onDragOver={(e) => { if (!dragId) return; e.preventDefault(); if (!over) setDropTarget({ zone: zone.key, index: nodes.length }); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setDropTarget(null); }}
      onDrop={(e) => { e.preventDefault(); onDrop(); }}
    >
      <div className="pb-slot-head">
        <span className="pb-slot-title"><Sparkles size={12} /> Custom slot · {zone.label}</span>
        <span className="pb-slot-reads" title={zone.hint}>
          {zone.reads.map((r) => {
            const Icon = READS_ICON[r] || Layers;
            return <span key={r} className="pb-tag"><Icon size={9} /> {READS_LABEL[r]}</span>;
          })}
        </span>
      </div>
      {nodes.length === 0 && !over && <div className="pb-slot-empty">{zone.hint}</div>}
      {nodes.map((n, i) => (
        <Fragment key={n.id}>
          {over && dropTarget.index === i && <div className="pb-drop-line" />}
          <CustomNode
            node={n}
            selected={selected?.type === 'node' && selected.id === n.id}
            problem={Boolean(problems[n.id])}
            dragging={dragId === n.id}
            onSelect={() => select({ type: 'node', id: n.id })}
            onToggle={() => toggle(n.id)}
            onDragStart={(e) => { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', n.id); startDrag(n.id); }}
            onDragEnd={endDrag}
            onDragOver={(e) => { if (!dragId) return; e.preventDefault(); e.stopPropagation(); setDropTarget({ zone: zone.key, index: indexFor(e, i) }); }}
          />
          {i < nodes.length - 1 && <div className="pb-inner-arrow"><ArrowRight size={14} style={{ transform: 'rotate(90deg)' }} /></div>}
        </Fragment>
      ))}
      {over && dropTarget.index >= nodes.length && <div className="pb-drop-line" />}
      <div style={{ marginTop: nodes.length ? 10 : 0 }}>
        <button type="button" className="pb-add" onClick={() => onAdd(zone.key)} disabled={limitReached} title={limitReached ? 'Custom step limit reached' : undefined}>
          <Plus size={14} /> Add step here
        </button>
      </div>
    </div>
  );
}

function Overview({ meta, onAdd }) {
  const first = meta.zones.find((z) => z.key === 'after_extraction') || meta.zones[0];
  return (
    <div className="pb-empty-insp">
      <h3>Build your own pipeline steps</h3>
      <div className="pb-help" style={{ marginTop: -6, fontSize: 12 }}>
        Add a step in any dashed slot, describe it in plain English, and the builder turns it into rules and AI checks you can review.
      </div>
      {Object.entries(KIND).map(([key, k]) => (
        <div key={key} className="pb-feature">
          <i style={{ background: k.soft, color: k.color }}>{key === 'no_ai' ? <ListChecks size={14} /> : key === 'ai' ? <Sparkles size={14} /> : <Cpu size={14} />}</i>
          <div><b style={{ color: 'var(--text)' }}>{k.label}</b> — {k.hint}. Decided automatically from the plan.</div>
        </div>
      ))}
      <div className="pb-callout">
        <CheckCircle size={14} style={{ flexShrink: 0, marginTop: 2 }} />
        <div><b>Your own validation rules:</b> click the <b>Validation</b> step and add a rule — a name and a plain-English description.</div>
      </div>
      <div className="pb-callout">
        <Lock size={14} style={{ flexShrink: 0, marginTop: 2 }} />
        <div>Built-in steps keep their fixed order. Custom steps go only where the data they need already exists — each slot shows what it can read.</div>
      </div>
      <button type="button" className="pb-btn pb-btn-primary" style={{ justifyContent: 'center' }} onClick={() => onAdd(first.key)}>
        <Plus size={14} /> Add a step after extraction
      </button>
    </div>
  );
}

function BuiltInChecks() {
  return (
    <div className="pb-section">
      <div className="pb-section-title"><CheckCircle size={12} /> Already checked on every document</div>
      {BUILT_IN_VALIDATION_CHECKS.map((c) => (
        <div key={c.title} style={{ display: 'flex', gap: 8, fontSize: 12, color: 'var(--text-dim)', lineHeight: 1.5, marginBottom: 7 }}>
          <span style={{ color: 'var(--success)', marginTop: 2 }}><CheckCircle size={12} /></span>
          <div>
            <b style={{ color: 'var(--text)' }}>{c.title}</b>
            {c.how && <span className="pb-tag" style={{ marginLeft: 6 }}>{c.how}</span>}
            <div>{c.text}</div>
          </div>
        </div>
      ))}
      <div className="pb-help">These are fixed. Anything specific to your business — formats, limits, ages, totals, expiry — add as your own rule below.</div>
    </div>
  );
}

function ValidationRulesList({ rules, problems, limit, validationOn, onSelect, onAdd, onToggle }) {
  return (
    <div className="pb-section">
      <div className="pb-section-title" style={{ justifyContent: 'space-between' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}><ListChecks size={12} /> Your validation rules · {rules.length}</span>
      </div>
      <div className="pb-help" style={{ marginTop: 0, marginBottom: 10 }}>
        Give each rule a name and describe it in plain English. Building it turns mechanical checks into code
        rules (instant, free) and uses AI only where judgement is needed.
        {!validationOn && ' The built-in validator is switched off, but your rules still run.'}
      </div>
      {rules.map((r) => {
        const kind = kindOf(r);
        const k = KIND[kind];
        const sev = SEVERITY[r.on_fail] || SEVERITY.review;
        const unbuilt = !(r.plan?.rules?.length || r.plan?.ai_checks?.length);
        const Icon = kind === 'no_ai' ? ListChecks : kind === 'ai' ? Sparkles : Cpu;
        return (
          <div
            key={r.id}
            className={`pb-node ${r.enabled ? '' : 'is-disabled'} ${problems[r.id] ? 'has-problem' : ''}`}
            style={{ '--kind': k.color, '--kind-soft': k.soft, '--kind-ring': k.ring, marginBottom: 8 }}
            onClick={() => onSelect(r.id)} role="button" tabIndex={0}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(r.id); } }}
          >
            <span className="pb-node-icon"><Icon size={16} /></span>
            <div className="pb-node-main">
              <div className="pb-node-name">
                {r.name || 'Untitled rule'}
                {problems[r.id] && <AlertTriangle size={13} color="var(--danger)" />}
              </div>
              <div className="pb-node-desc">{r.plan?.summary || r.description || 'Describe what this rule checks'}</div>
              <div className="pb-node-tags">
                {unbuilt ? <span className="pb-tag">Not built yet</span> : <span className="pb-kind-tag">{k.label}</span>}
                <span className="pb-tag" style={{ color: sev.color, background: sev.soft, borderColor: 'transparent' }}>{sev.short}</span>
                {isStale(r) && <span className="pb-tag" style={{ color: 'var(--warn)' }}>Rebuild needed</span>}
                {(r.applies_to || []).length > 0 && <span className="pb-tag">{r.applies_to.length} doc type{r.applies_to.length > 1 ? 's' : ''}</span>}
              </div>
            </div>
            <Switch on={r.enabled} onClick={() => onToggle(r.id)} label={r.enabled ? 'Switch rule off' : 'Switch rule on'} />
          </div>
        );
      })}
      <button type="button" className="pb-add" onClick={() => onAdd()} disabled={rules.length >= limit} title={rules.length >= limit ? 'Validation rule limit reached' : undefined}>
        <Plus size={14} /> Add validation rule
      </button>
      <span className="pb-label" style={{ marginTop: 14 }}>Or start from an example</span>
      <div className="pb-pills">
        {EXAMPLE_RULES.map((ex) => (
          <button type="button" key={ex.name} className="pb-pill" disabled={rules.length >= limit} onClick={() => onAdd(ex)} title={ex.description}>
            <Plus size={11} /> {ex.name}
          </button>
        ))}
      </div>
    </div>
  );
}

function StepModelControls({ step, cfg, catalog, onPatch }) {
  const models = catalog.models || [];
  const agentDefault = catalog.agent_defaults?.[step.key];
  const options = stepModels(models, step.needs);
  const effectiveId = cfg.model || agentDefault?.model || '';
  const effective = findModel(models, effectiveId);
  const canReason = effective ? Boolean(effective.capabilities?.reasoning) : true;
  const known = !cfg.model || options.some((m) => m.id === cfg.model);
  const ocrOpts = step.ocr ? ocrModels(models) : [];

  const setModel = (model) => {
    const next = findModel(models, model || agentDefault?.model || '');
    onPatch({ model, ...(next && !next.capabilities?.reasoning ? { reasoning_effort: '' } : {}) });
  };

  return (
    <>
      <span className="pb-label">Model</span>
      {models.length ? (
        <select className="pb-select" value={cfg.model || ''} onChange={(e) => setModel(e.target.value)}>
          <option value="">Agent default{agentDefault?.model ? ` (${agentDefault.model})` : ''}</option>
          {!known && <option value={cfg.model}>{cfg.model} (not in list)</option>}
          {options.map((m) => (
            <option key={m.id} value={m.id}>{m.id}{m.capabilities?.reasoning ? '  · reasoning' : ''}{m.capabilities?.vision ? '  · vision' : ''}</option>
          ))}
        </select>
      ) : (
        <input className="pb-input" value={cfg.model || ''} placeholder={agentDefault?.model || 'model id'} onChange={(e) => setModel(e.target.value.trim())} />
      )}
      <div className="pb-help">
        Only models that can do this step are listed{(step.needs || []).length ? ` (needs ${step.needs.join(', ').replace(/_/g, ' ')})` : ''}.
        A model you pick runs this step's Studio agent instructions; "Agent default" uses the model set on the agent in Mistral Studio.
        {catalog.models_error && ' Live model list unavailable — type a model id.'}
      </div>

      <span className="pb-label" style={{ marginTop: 12 }}>Reasoning</span>
      <select className="pb-select" value={canReason ? (cfg.reasoning_effort || '') : ''} disabled={!canReason} onChange={(e) => onPatch({ reasoning_effort: e.target.value })}>
        {REASONING.map((r) => <option key={r.value || 'default'} value={r.value}>{r.label}</option>)}
      </select>
      <div className="pb-help">{canReason ? 'Higher is more thorough but slower. A level the model does not accept is swapped for the nearest one.' : `${effectiveId} has no adjustable reasoning.`}</div>

      {step.ocr && (
        <>
          <span className="pb-label" style={{ marginTop: 12 }}>OCR model</span>
          <select className="pb-select" value={cfg.ocr_model || ''} onChange={(e) => onPatch({ ocr_model: e.target.value })}>
            <option value="">Built-in default{catalog.default_ocr_model ? ` (${catalog.default_ocr_model})` : ''}</option>
            {cfg.ocr_model && !ocrOpts.some((m) => m.id === cfg.ocr_model) && <option value={cfg.ocr_model}>{cfg.ocr_model}</option>}
            {ocrOpts.map((m) => <option key={m.id} value={m.id}>{m.id}</option>)}
          </select>
        </>
      )}
    </>
  );
}

function StepInfo({ step, enabled, agentModel, cfg, catalog, onPatch, onOpenSettings, children }) {
  const Icon = STEP_ICON[step.key] || Workflow;
  return (
    <>
      <div className="pb-insp-head">
        <span className="pb-step-icon"><Icon size={18} /></span>
        <div>
          <div style={{ fontSize: 15, fontWeight: 800, color: 'var(--text)' }}>{step.label}</div>
          <div style={{ fontSize: 11.5, color: 'var(--muted)' }}>Built-in step · {step.locked ? 'required' : enabled ? 'on' : 'skipped'}</div>
        </div>
        {!step.locked && cfg && (
          <Switch on={enabled} onClick={() => onPatch({ enabled: !enabled })} label={enabled ? 'Skip this step' : 'Run this step'} />
        )}
      </div>
      <div className="pb-insp-body">
        <div className="pb-section">
          <div className="pb-section-title">What it does</div>
          <div style={{ fontSize: 12.5, color: 'var(--text-dim)', lineHeight: 1.55 }}>{step.description}</div>
        </div>
        <div className="pb-section">
          <div className="pb-section-title"><Cpu size={12} /> {step.key === 'validation' ? 'Built-in validator runs on' : 'Runs on'}</div>
          <div style={{ fontSize: 12.5, color: 'var(--text-dim)', marginBottom: step.agent_env || step.ocr ? 10 : 0 }}>
            {step.agent_env ? `Mistral Studio agent · now using ${agentModel || 'the agent default model'}` : 'Plain code — no AI model'}
            {step.key === 'validation' && (
              <div className="pb-help">This model is only for the built-in checks. Your own validation rules below do not use it — each rule uses AI only if it needs judgement, with the model set inside that rule.</div>
            )}
          </div>
          {(step.agent_env || step.ocr) && cfg && catalog && <StepModelControls step={step} cfg={cfg} catalog={catalog} onPatch={onPatch} />}
        </div>
        {children}
        <div className="pb-section">
          <div className="pb-help" style={{ marginTop: 0 }}>
            Changes here are saved with <b>Save pipeline</b> and apply to new uploads. The same settings are in Settings → Pipeline &amp; Models.
          </div>
          <button type="button" className="pb-btn" style={{ marginTop: 10 }} onClick={onOpenSettings}><Settings2 size={14} /> Open Pipeline &amp; Models</button>
        </div>
      </div>
    </>
  );
}

export function PipelineBuilder() {
  const { toast, features } = useApp();
  const navigate = useNavigate();
  const [settings, setSettings] = useState(null);
  const [catalog, setCatalog] = useState(null);
  const [meta, setMeta] = useState(null);
  const [nodes, setNodes] = useState([]);
  const [baseline, setBaseline] = useState('[]');
  const [rules, setRules] = useState([]);              // customer validation rules
  const [rulesBaseline, setRulesBaseline] = useState('[]');
  const [stepsBaseline, setStepsBaseline] = useState('{}'); // built-in step on/off + model
  const [documents, setDocuments] = useState([]);
  const [selected, setSelected] = useState(null);
  const [problems, setProblems] = useState({});
  const [estimate, setEstimate] = useState(0);
  const [dragId, setDragId] = useState(null);
  const [dropTarget, setDropTarget] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const [cfg, cat, m] = await Promise.all([getPipelineSettings(), getPipelineCatalog(), getNodesMeta()]);
        if (!active) return;
        setSettings(cfg); setCatalog(cat); setMeta(m);
        setNodes(cfg.custom_nodes || []);
        setBaseline(JSON.stringify(cfg.custom_nodes || []));
        setRules(cfg.validation_rules || []);
        setRulesBaseline(JSON.stringify(cfg.validation_rules || []));
        setStepsBaseline(JSON.stringify(cfg.steps || {}));
      } catch (err) {
        if (active) toast(err.message || 'Could not load the pipeline', 'error');
      } finally {
        if (active) setLoading(false);
      }
      try {
        const docs = await listDocuments(1, 100);
        const list = Array.isArray(docs) ? docs : (docs?.documents || docs?.items || []);
        if (active) setDocuments(list.filter((d) => d.doc_type && !['failed', 'error', 'deleted'].includes(d.status)));
      } catch { /* test picker stays empty */ }
    })();
    return () => { active = false; };
  }, [toast]);

  // Live validation — marks the exact card that needs fixing.
  useEffect(() => {
    if (!meta) return undefined;
    const t = setTimeout(() => {
      validateNodes(nodes, rules)
        .then((r) => { setProblems(r.problems || {}); setEstimate(r.estimate_seconds || 0); })
        .catch(() => {});
    }, 350);
    return () => clearTimeout(t);
  }, [nodes, rules, meta]);

  const dirty = JSON.stringify(nodes) !== baseline || JSON.stringify(rules) !== rulesBaseline
    || (settings ? JSON.stringify(settings.steps || {}) !== stepsBaseline : false);

  // Validation rules are edited with the same inspector as custom steps; their
  // pseudo-slot ("validation") is not a canvas slot, so it is added only here.
  const ruleMeta = useMemo(
    () => (meta ? { ...meta, zones: [...meta.zones, ...(meta.validation_zone ? [meta.validation_zone] : [])] } : null),
    [meta],
  );

  const visibleSteps = useMemo(() => {
    if (!catalog) return [];
    const f = catalog.features || features || {};
    return catalog.steps.filter((s) => !s.feature || f[s.feature]);
  }, [catalog, features]);

  const zoneBefore = useMemo(() => {
    const map = {};
    (meta?.zones || []).forEach((z) => { map[z.before_step] = z; });
    return map;
  }, [meta]);

  const stepEnabled = (key) => settings?.steps?.[key]?.enabled !== false;
  const agentModel = (key) => settings?.steps?.[key]?.model || catalog?.agent_defaults?.[key]?.model || '';
  const limit = meta?.limits?.nodes || 12;

  const addNode = useCallback((zoneKey) => {
    if (nodes.length >= limit) { toast(`At most ${limit} custom steps`, 'warn'); return; }
    const n = blankNode(zoneKey);
    setNodes((prev) => [...prev, n]);
    setSelected({ type: 'node', id: n.id });
  }, [nodes.length, limit, toast]);

  const ruleLimit = meta?.limits?.validation_rules || 25;
  const patchStep = (key, patch) => setSettings((prev) => ({
    ...prev, steps: { ...prev.steps, [key]: { ...prev.steps[key], ...patch } },
  }));
  const addRule = (example) => {
    if (rules.length >= ruleLimit) { toast(`At most ${ruleLimit} validation rules`, 'warn'); return; }
    const r = { ...blankValidationRule(), ...(example || {}) };
    setRules((prev) => [...prev, r]);
    setSelected({ type: 'rule', id: r.id });
  };
  const updateRule = (next) => setRules((prev) => prev.map((r) => (r.id === next.id ? next : r)));
  const deleteRule = (id) => { setRules((prev) => prev.filter((r) => r.id !== id)); setSelected({ type: 'step', key: 'validation' }); };
  const toggleRule = (id) => setRules((prev) => prev.map((r) => (r.id === id ? { ...r, enabled: !r.enabled } : r)));

  const updateNode = (next) => setNodes((prev) => prev.map((n) => (n.id === next.id ? next : n)));
  const deleteNode = (id) => { setNodes((prev) => prev.filter((n) => n.id !== id)); setSelected(null); };
  const toggleNode = (id) => setNodes((prev) => prev.map((n) => (n.id === id ? { ...n, enabled: !n.enabled } : n)));

  const dropNode = () => {
    if (!dragId || !dropTarget) { setDropTarget(null); return; }
    setNodes((prev) => {
      const moving = prev.find((n) => n.id === dragId);
      if (!moving) return prev;
      const rest = prev.filter((n) => n.id !== dragId);
      const inZone = rest.filter((n) => n.zone === dropTarget.zone);
      const prevInZone = prev.filter((n) => n.zone === dropTarget.zone);
      let idx = dropTarget.index;
      const oldIdx = prevInZone.findIndex((n) => n.id === dragId);
      if (oldIdx !== -1 && oldIdx < idx) idx -= 1;   // removing it shifted the list
      const anchor = inZone[idx];
      const moved = { ...moving, zone: dropTarget.zone };
      const out = [...rest];
      const at = anchor ? out.findIndex((n) => n.id === anchor.id) : (inZone.length ? out.findIndex((n) => n.id === inZone[inZone.length - 1].id) + 1 : out.length);
      out.splice(at, 0, moved);
      return out;
    });
    setDropTarget(null);
    setDragId(null);
  };

  const save = async () => {
    setSaving(true);
    try {
      // A rule the customer only named and described is built here, so
      // "write a rule, press save" just works.
      let readyRules = rules;
      const unbuilt = rules.filter((r) => !(r.plan?.rules?.length || r.plan?.ai_checks?.length) && (r.description || '').trim().length >= 5);
      if (unbuilt.length) {
        toast(`Building ${unbuilt.length} validation rule${unbuilt.length > 1 ? 's' : ''}…`, 'info');
        const built = await Promise.all(unbuilt.map(async (r) => {
          const out = await compileNode({ name: r.name, description: r.description, zone: 'validation', appliesTo: r.applies_to });
          const suggested = out.plan.suggested_class;
          return {
            ...r,
            plan: { rules: out.plan.rules, ai_checks: out.plan.ai_checks, summary: out.plan.summary },
            built_from: r.description,
            ...(r.model_class === 'auto' && suggested && suggested !== 'auto' ? { model_class: suggested, model: '' } : {}),
          };
        }));
        const byId = Object.fromEntries(built.map((r) => [r.id, r]));
        readyRules = rules.map((r) => byId[r.id] || r);
        setRules(readyRules);
      }

      const check = await validateNodes(nodes, readyRules);
      if (!check.ok) {
        setProblems(check.problems);
        const firstNode = Object.keys(check.problems).find((k) => nodes.some((n) => n.id === k));
        const firstRule = Object.keys(check.problems).find((k) => readyRules.some((r) => r.id === k));
        if (firstNode) setSelected({ type: 'node', id: firstNode });
        else if (firstRule) setSelected({ type: 'rule', id: firstRule });
        toast(firstRule && !firstNode ? 'Fix the highlighted validation rules before saving' : 'Fix the highlighted steps before saving', 'error');
        return;
      }
      const saved = await savePipelineSettings({ ...settings, custom_nodes: nodes, validation_rules: readyRules });
      setSettings(saved);
      setNodes(saved.custom_nodes || []);
      setBaseline(JSON.stringify(saved.custom_nodes || []));
      setRules(saved.validation_rules || []);
      setRulesBaseline(JSON.stringify(saved.validation_rules || []));
      setStepsBaseline(JSON.stringify(saved.steps || {}));
      toast('Pipeline saved ✓ — new uploads use these steps and rules', 'success');
    } catch (err) {
      toast(err.message || 'Could not save the pipeline', 'error');
    } finally {
      setSaving(false);
    }
  };

  const discard = () => {
    setNodes(JSON.parse(baseline));
    setRules(JSON.parse(rulesBaseline));
    setSettings((prev) => (prev ? { ...prev, steps: JSON.parse(stepsBaseline) } : prev));
    setSelected(null);
  };

  if (loading) {
    return <div className="page" style={{ display: 'grid', placeItems: 'center', minHeight: 400, color: 'var(--muted)' }}><Loader2 className="pb-spin" /></div>;
  }
  if (!meta || !catalog || !settings) {
    return <div className="page"><div className="pb-callout danger">The Pipeline Builder could not load. Check that the backend is running.</div></div>;
  }

  const aiChecks = [...nodes, ...rules].filter((n) => n.enabled).reduce((s, n) => s + (n.plan?.ai_checks?.length || 0), 0);
  const ruleProblem = rules.some((r) => problems[r.id]) || Boolean(problems._validation);
  const stepsOn = visibleSteps.filter((s) => stepEnabled(s.key)).length;
  const slotCtx = {
    selected, problems, dragId, dropTarget, setDropTarget, onDrop: dropNode, onAdd: addNode,
    select: setSelected, toggle: toggleNode, startDrag: setDragId,
    endDrag: () => { setDragId(null); setDropTarget(null); }, limitReached: nodes.length >= limit,
  };
  const selNode = selected?.type === 'node' ? nodes.find((n) => n.id === selected.id) : null;
  const selStep = selected?.type === 'step' ? visibleSteps.find((s) => s.key === selected.key) : null;
  const selRule = selected?.type === 'rule' ? rules.find((r) => r.id === selected.id) : null;

  return (
    <div className="page pb-page">
      <div className="pb-header">
        <div className="pb-title">
          <span className="pb-title-icon"><Workflow size={20} /></span>
          <div>
            <h1>Pipeline Builder</h1>
            <p>Add your own steps to the document pipeline — rules, AI checks, or both.</p>
          </div>
        </div>
        <div className="pb-stats">
          <div className="pb-stat"><b>{stepsOn}/{visibleSteps.length}</b><span>Built-in on</span></div>
          <div className="pb-stat"><b>{nodes.length}</b><span>Custom steps</span></div>
          <div className="pb-stat"><b>{rules.length}</b><span>Validation rules</span></div>
          <div className="pb-stat"><b>{aiChecks}</b><span>AI checks</span></div>
          <div className="pb-stat"><b>{estimate ? `+${estimate}s` : '+0s'}</b><span>Per document</span></div>
        </div>
        <div className="pb-actions">
          {dirty && <span className="pb-dirty">Unsaved</span>}
          <button type="button" className="pb-btn pb-btn-ghost" onClick={discard} disabled={!dirty || saving}><RotateCcw size={13} /> Discard</button>
          <button type="button" className="pb-btn pb-btn-primary" onClick={save} disabled={saving || !dirty}>
            {saving ? <Loader2 size={14} className="pb-spin" /> : <Save size={14} />} Save pipeline
          </button>
        </div>
      </div>

      <div className="pb-body">
        <div className="pb-canvas">
          <div className="pb-legend">
            <span className="pb-chip"><span className="pb-dot" style={{ background: 'var(--accent)' }} /> Built-in</span>
            {Object.entries(KIND).map(([key, k]) => (
              <span key={key} className="pb-chip"><span className="pb-dot" style={{ background: k.color }} /> {k.label}</span>
            ))}
            <span className="pb-chip"><Lock size={10} /> Required</span>
            <span className="pb-chip" style={{ borderStyle: 'dashed' }}>Dashed = add here</span>
          </div>

          <div className="pb-rail">
            {visibleSteps.map((step, i) => {
              const zone = zoneBefore[step.key];
              const zoneNodes = zone ? nodes.filter((n) => n.zone === zone.key) : [];
              return (
                <Fragment key={step.key}>
                  {zone && (
                    <>
                      <Slot zone={zone} nodes={zoneNodes} ctx={slotCtx} />
                      <Arrow muted={!stepEnabled(step.key)} />
                    </>
                  )}
                  <StepNode
                    step={step}
                    enabled={stepEnabled(step.key)}
                    agentModel={step.agent_env ? agentModel(step.key) : ''}
                    selected={(selected?.type === 'step' && selected.key === step.key) || (step.key === 'validation' && selected?.type === 'rule')}
                    onSelect={() => setSelected({ type: 'step', key: step.key })}
                    ruleCount={step.key === 'validation' ? rules.length : 0}
                    ruleProblem={step.key === 'validation' && ruleProblem}
                  />
                  {i < visibleSteps.length - 1 && <Arrow muted={!stepEnabled(visibleSteps[i + 1].key) && !zoneBefore[visibleSteps[i + 1].key]} />}
                </Fragment>
              );
            })}
          </div>
        </div>

        <aside className="pb-inspector">
          {selNode ? (
            <NodeInspector
              key={selNode.id}
              node={selNode}
              meta={meta}
              problems={problems[selNode.id] || []}
              documents={documents}
              onChange={updateNode}
              onDelete={() => deleteNode(selNode.id)}
              toast={toast}
            />
          ) : selRule ? (
            <NodeInspector
              key={selRule.id}
              variant="rule"
              node={selRule}
              meta={ruleMeta}
              failOptions={SEVERITY}
              problems={problems[selRule.id] || []}
              documents={documents}
              onChange={updateRule}
              onDelete={() => deleteRule(selRule.id)}
              onBack={() => setSelected({ type: 'step', key: 'validation' })}
              toast={toast}
            />
          ) : selStep ? (
            <StepInfo
              step={selStep}
              enabled={stepEnabled(selStep.key)}
              agentModel={agentModel(selStep.key)}
              cfg={settings.steps?.[selStep.key]}
              catalog={catalog}
              onPatch={(patch) => patchStep(selStep.key, patch)}
              onOpenSettings={() => navigate('/settings')}
            >
              {selStep.key === 'validation' && <BuiltInChecks />}
              {selStep.key === 'validation' && (
                <ValidationRulesList
                  rules={rules}
                  problems={problems}
                  limit={ruleLimit}
                  validationOn={stepEnabled('validation')}
                  onSelect={(id) => setSelected({ type: 'rule', id })}
                  onAdd={addRule}
                  onToggle={toggleRule}
                />
              )}
            </StepInfo>
          ) : (
            <Overview meta={meta} onAdd={addNode} />
          )}
        </aside>
      </div>
    </div>
  );
}

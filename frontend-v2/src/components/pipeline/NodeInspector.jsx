import { useEffect, useMemo, useState } from 'react';
import {
  Sparkles, Trash2, Plus, Play, Loader2, Check, X, Minus, Brain, Zap, Gauge, Rocket,
  Wand2, Image as ImageIcon, ListChecks, ShieldAlert, Cpu, Info, AlertTriangle,
} from 'lucide-react';
import { compileNode, getNodeFields, testNode } from '../../api/client';
import { KIND, ON_FAIL, REASONING, READS_LABEL, kindOf, isStale } from './constants';

const CLASS_ICON = { auto: Wand2, fast: Zap, balanced: Gauge, powerful: Rocket, reasoning: Brain };

function Section({ title, icon: Icon, children, right }) {
  return (
    <div className="pb-section">
      <div className="pb-section-title" style={{ justifyContent: 'space-between' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>{Icon && <Icon size={12} />}{title}</span>
        {right}
      </div>
      {children}
    </div>
  );
}

const VALUE_PLACEHOLDER = {
  field: 'other field', fields: 'field_a, field_b', date: 'YYYY-MM-DD or today+30', number: 'number', text: 'value',
};

function RuleRow({ rule, fields, operators, onChange, onRemove }) {
  const op = operators.find((o) => o.key === rule.op);
  const known = fields.some((f) => f.key === rule.field);
  const valueKind = op?.value_kind || 'text';
  const knownValueField = fields.some((f) => f.key === rule.value);
  return (
    <div className="pb-plan-row">
      <select className="pb-select" value={rule.field} onChange={(e) => onChange({ ...rule, field: e.target.value })}>
        {!known && <option value={rule.field}>{rule.field || 'Choose field'}</option>}
        {fields.map((f) => <option key={f.key} value={f.key}>{f.key}</option>)}
      </select>
      <select className="pb-select" value={rule.op} onChange={(e) => onChange({ ...rule, op: e.target.value })}>
        {operators.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
      </select>
      {valueKind === 'field' ? (
        <select className="pb-select" value={rule.value || ''} onChange={(e) => onChange({ ...rule, value: e.target.value })}>
          <option value="">Choose field</option>
          {rule.value && !knownValueField && <option value={rule.value}>{rule.value}</option>}
          {fields.map((f) => <option key={f.key} value={f.key}>{f.key}</option>)}
        </select>
      ) : (
        <input
          className="pb-input" value={rule.value || ''} disabled={op && !op.needs_value}
          placeholder={op && !op.needs_value ? '—' : VALUE_PLACEHOLDER[valueKind] || 'value'}
          onChange={(e) => onChange({ ...rule, value: e.target.value })}
        />
      )}
      <button type="button" className="pb-icon-btn" aria-label="Remove rule" onClick={onRemove}><Trash2 size={14} /></button>
    </div>
  );
}

function ResultView({ data }) {
  const r = data.result;
  const tone = {
    pass: { color: 'var(--success)', soft: 'var(--success-dim)', text: 'Passed' },
    fail: { color: 'var(--danger)', soft: 'var(--danger-dim)', text: 'Failed' },
    error: { color: 'var(--warn)', soft: 'var(--warn-dim)', text: 'Could not run' },
    skipped: { color: 'var(--muted)', soft: 'var(--card-alt)', text: 'Skipped' },
  }[r.status] || { color: 'var(--muted)', soft: 'var(--card-alt)', text: r.status };
  return (
    <div className="pb-result">
      <div className="pb-result-head" style={{ background: tone.soft, color: tone.color }}>
        <span>{tone.text} · {data.document?.filename}</span>
        <span style={{ fontWeight: 600 }}>{r.seconds}s</span>
      </div>
      {(r.items || []).map((it, i) => (
        <div key={i} className="pb-result-row">
          <span style={{ marginTop: 1, color: it.passed === true ? 'var(--success)' : it.passed === false ? 'var(--danger)' : 'var(--muted)' }}>
            {it.passed === true ? <Check size={14} /> : it.passed === false ? <X size={14} /> : <Minus size={14} />}
          </span>
          <div style={{ minWidth: 0 }}>
            <b>{it.type === 'ai' ? 'AI · ' : 'Rule · '}{it.label}</b>
            <div>{it.reason}</div>
            {it.model && <div style={{ fontSize: 10.5, color: 'var(--muted)', marginTop: 2 }}>{it.model}{it.reasoning_effort ? ` · reasoning ${it.reasoning_effort}` : ''} · {it.seconds}s</div>}
          </div>
        </div>
      ))}
      {!(r.items || []).length && <div className="pb-result-row">{r.reason}</div>}
    </div>
  );
}

/**
 * Inspector for one customer-built check. `variant="step"` edits a custom
 * pipeline step on the canvas; `variant="rule"` edits a validation rule inside
 * the built-in Validation step — same node model, worded for a rule, with the
 * rule's severity instead of the step's "on fail".
 */
export function NodeInspector({ node, meta, problems = [], documents = [], onChange, onDelete, toast, variant = 'step', failOptions = ON_FAIL, onBack }) {
  const isRule = variant === 'rule';
  const noun = isRule ? 'rule' : 'step';
  const Noun = isRule ? 'Rule' : 'Step';
  const [fields, setFields] = useState([]);
  const [compiling, setCompiling] = useState(false);
  const [notes, setNotes] = useState([]);
  const [testDoc, setTestDoc] = useState('');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);

  const zone = meta.zones.find((z) => z.key === node.zone);
  const imageOk = zone?.reads.includes('image');
  const kind = kindOf(node);
  const k = KIND[kind];
  const appliesKey = (node.applies_to || []).join(',');

  useEffect(() => {
    let active = true;
    getNodeFields(node.zone, node.applies_to || [])
      .then((f) => { if (active) setFields(f); })
      .catch(() => {});
    return () => { active = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [node.zone, appliesKey]);

  const set = (patch) => onChange({ ...node, ...patch });
  const setPlan = (patch) => set({ plan: { ...node.plan, ...patch } });
  const rules = node.plan?.rules || [];
  const checks = node.plan?.ai_checks || [];

  const needsVision = checks.some((c) => c.reads_image);
  const cls = meta.model_classes.find((c) => c.key === (node.model_class || 'auto'));
  const classModels = useMemo(() => {
    const pool = node.model_class && node.model_class !== 'auto'
      ? (cls?.models || [])
      : meta.model_classes.flatMap((c) => c.models || []);
    return pool.filter((m) => !needsVision || m.vision);
  }, [cls, meta.model_classes, node.model_class, needsVision]);
  const chosen = classModels.find((m) => m.id === node.model);
  const reasoningKnown = !node.model || Boolean(chosen);
  const canReason = node.model ? Boolean(chosen?.reasoning) : true;

  const build = async () => {
    if ((node.description || '').trim().length < 5) {
      toast(`Describe what the ${noun} should check first`, 'warn');
      return;
    }
    setCompiling(true);
    try {
      const out = await compileNode({ name: node.name, description: node.description, zone: node.zone, appliesTo: node.applies_to });
      const suggested = out.plan.suggested_class;
      set({
        plan: { rules: out.plan.rules, ai_checks: out.plan.ai_checks, summary: out.plan.summary },
        ...(node.model_class === 'auto' && suggested && suggested !== 'auto' ? { model_class: suggested, model: '' } : {}),
        ...(isRule ? { built_from: node.description } : {}),
      });
      setNotes(out.notes || []);
      toast(`Plan ready — ${out.plan.rules.length} rule(s), ${out.plan.ai_checks.length} AI check(s). Review it below.`, 'success');
    } catch (err) {
      toast(err.message || 'Could not build the plan', 'error');
    } finally {
      setCompiling(false);
    }
  };

  const runTest = async () => {
    if (!testDoc) { toast('Pick a processed document to test on', 'warn'); return; }
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(await testNode(node, testDoc));
    } catch (err) {
      toast(err.message || 'Test failed', 'error');
    } finally {
      setTesting(false);
    }
  };

  const toggleType = (key) => {
    const cur = new Set(node.applies_to || []);
    if (cur.has(key)) cur.delete(key); else cur.add(key);
    set({ applies_to: [...cur].sort() });
  };

  const fieldOptions = fields.length ? fields : [{ key: 'doc_type', label: 'Document type' }];
  const stale = isRule && isStale(node);
  const firstField = fieldOptions[0]?.key || 'doc_type';

  return (
    <>
      <div className="pb-insp-head" style={{ '--kind': k.color }}>
        <div className="pb-node-icon" style={{ '--kind': k.color, '--kind-soft': k.soft, width: 38, height: 38 }}>
          {kind === 'no_ai' ? <ListChecks size={18} /> : kind === 'ai' ? <Sparkles size={18} /> : <Cpu size={18} />}
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          {isRule && onBack && (
            <button type="button" className="pb-link" style={{ marginTop: 0, marginBottom: 2, paddingLeft: 7 }} onClick={onBack}>← All validation rules</button>
          )}
          <input className="pb-input pb-name-input" value={node.name} maxLength={80} onChange={(e) => set({ name: e.target.value })} aria-label={`${Noun} name`} />
          <div style={{ display: 'flex', gap: 6, marginTop: 4, paddingLeft: 7, alignItems: 'center', flexWrap: 'wrap' }}>
            <span className="pb-kind-tag" style={{ '--kind': k.color, '--kind-soft': k.soft }}>{k.label}</span>
            <span style={{ fontSize: 11, color: 'var(--muted)' }}>{k.hint}</span>
          </div>
        </div>
        <button type="button" className="pb-icon-btn" aria-label={`Delete ${noun}`} title={`Delete ${noun}`} onClick={onDelete}><Trash2 size={16} /></button>
      </div>

      <div className="pb-insp-body">
        {problems.length > 0 && (
          <div className="pb-callout danger" style={{ marginTop: 14 }}>
            <AlertTriangle size={15} style={{ flexShrink: 0, color: 'var(--danger)' }} />
            <div>{problems.map((p, i) => <div key={i}>{p}</div>)}</div>
          </div>
        )}

        <Section title={`Describe the ${noun}`} icon={Info}>
          <textarea
            className="pb-textarea" value={node.description} maxLength={4000}
            placeholder={isRule
              ? 'The expiry date must be after the issue date and the ID must not be expired. The applicant must be at least 18.'
              : 'PAN must be a valid format. The name should match the applicant. If the amount is over 10 lakh, also check the signature.'}
            onChange={(e) => set({ description: e.target.value })}
          />
          <div style={{ marginTop: 12 }}>
            <span className="pb-label">Applies to</span>
            <div className="pb-pills">
              <button type="button" className={`pb-pill ${(node.applies_to || []).length === 0 ? 'on' : ''}`} onClick={() => set({ applies_to: [] })}>All document types</button>
              {meta.doc_types.map((d) => (
                <button type="button" key={d.key} className={`pb-pill ${(node.applies_to || []).includes(d.key) ? 'on' : ''}`} onClick={() => toggleType(d.key)}>{d.label}</button>
              ))}
            </div>
          </div>
          <button type="button" className="pb-btn pb-btn-primary" style={{ marginTop: 14, width: '100%', justifyContent: 'center', boxSizing: 'border-box' }} onClick={build} disabled={compiling}>
            {compiling ? <Loader2 size={14} className="pb-spin" /> : <Sparkles size={14} />}
            {compiling ? 'Building plan…' : (rules.length || checks.length ? 'Rebuild plan from description' : 'Build plan with AI')}
          </button>
          <div className="pb-help">The description is turned into rules (free, instant) and AI checks (only for judgment). You review and edit the plan before saving.</div>
          {stale && (
            <div className="pb-callout warn" style={{ marginTop: 10 }}>
              <AlertTriangle size={14} style={{ flexShrink: 0 }} />
              <div>The description changed after the plan was built. Rebuild the plan, or the old plan is what runs.</div>
            </div>
          )}
          {notes.length > 0 && (
            <div className="pb-callout warn" style={{ marginTop: 10 }}>
              <Info size={14} style={{ flexShrink: 0 }} />
              <div>{notes.map((n, i) => <div key={i}>{n}</div>)}</div>
            </div>
          )}
        </Section>

        <Section
          title={`Plan · ${rules.length} rule${rules.length === 1 ? '' : 's'} · ${checks.length} AI check${checks.length === 1 ? '' : 's'}`}
          icon={ListChecks}
        >
          {node.plan?.summary && <div className="pb-help" style={{ marginTop: 0, marginBottom: 10 }}>{node.plan.summary}</div>}

          <span className="pb-label" style={{ color: KIND.no_ai.color }}>Rules — run first, no AI</span>
          {rules.map((r, i) => (
            <RuleRow
              key={i} rule={r} fields={fieldOptions} operators={meta.operators}
              onChange={(nr) => setPlan({ rules: rules.map((x, j) => (j === i ? nr : x)) })}
              onRemove={() => setPlan({ rules: rules.filter((_, j) => j !== i) })}
            />
          ))}
          <button type="button" className="pb-link" onClick={() => setPlan({ rules: [...rules, { field: firstField, op: 'exists', value: '', label: '' }] })}>
            <Plus size={13} /> Add rule
          </button>

          <span className="pb-label" style={{ color: KIND.ai.color, marginTop: 16 }}>AI checks — only for judgment</span>
          {checks.map((c, i) => {
            const upd = (patch) => setPlan({ ai_checks: checks.map((x, j) => (j === i ? { ...x, ...patch } : x)) });
            return (
              <div key={i} className="pb-plan-card" style={{ '--kind': KIND.ai.color }}>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6 }}>
                  <input className="pb-input" value={c.label || ''} placeholder="Short label" onChange={(e) => upd({ label: e.target.value })} />
                  <button type="button" className="pb-icon-btn" aria-label="Remove AI check" onClick={() => setPlan({ ai_checks: checks.filter((_, j) => j !== i) })}><Trash2 size={14} /></button>
                </div>
                <textarea className="pb-textarea" style={{ minHeight: 60 }} value={c.instruction} placeholder="Passes when…" onChange={(e) => upd({ instruction: e.target.value })} />
                <div style={{ display: 'flex', gap: 14, marginTop: 8, flexWrap: 'wrap', fontSize: 11.5, color: 'var(--text-dim)' }}>
                  <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
                    <input type="checkbox" checked={Boolean(c.when)} onChange={(e) => upd({ when: e.target.checked ? { field: firstField, op: 'exists', value: '' } : null })} />
                    Only when…
                  </label>
                  {imageOk && (
                    <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
                      <input type="checkbox" checked={Boolean(c.reads_image)} onChange={(e) => upd({ reads_image: e.target.checked })} />
                      <ImageIcon size={12} /> Reads the page image
                    </label>
                  )}
                </div>
                {c.when && (
                  <div style={{ marginTop: 8 }}>
                    <RuleRow rule={c.when} fields={fieldOptions} operators={meta.operators} onChange={(w) => upd({ when: w })} onRemove={() => upd({ when: null })} />
                  </div>
                )}
              </div>
            );
          })}
          <button type="button" className="pb-link" onClick={() => setPlan({ ai_checks: [...checks, { label: '', instruction: '', reads: [], reads_image: false, when: null }] })}>
            <Plus size={13} /> Add AI check
          </button>
          {!rules.length && !checks.length && (
            <div className="pb-help">No checks yet — build the plan from your description, or add rules and AI checks by hand.</div>
          )}
        </Section>

        <Section title={isRule ? 'Severity — if the rule fails' : 'If the step fails'} icon={ShieldAlert}>
          <div className="pb-seg">
            {Object.entries(failOptions).map(([key, o]) => (
              <button type="button" key={key} className={`pb-seg-opt ${node.on_fail === key ? 'on' : ''}`} style={{ '--opt': o.color, '--opt-soft': o.soft }} onClick={() => set({ on_fail: key })}>
                <span className="pb-radio" />
                <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text)' }}>{o.label}</span>
              </button>
            ))}
          </div>
          {node.on_fail === 'review' && <div className="pb-help">Pauses the document for a person — even when the built-in Human Review step is switched off.</div>}
          {isRule && node.on_fail === 'flag' && <div className="pb-help">Shown with the document's results; processing carries on.</div>}
          {isRule && node.on_fail === 'reject' && <div className="pb-help">The document is rejected with this rule's reason.</div>}
          {isRule && <div className="pb-help">If an AI check cannot run, the rule never passes silently: it asks for review (warning-only rules stay warnings).</div>}
        </Section>

        <Section title="Model" icon={Cpu}>
          {checks.length === 0 ? (
            <div className="pb-callout teal"><Zap size={15} style={{ flexShrink: 0 }} /><div><b>No AI needed.</b> This {noun} is rules only — it runs instantly and costs nothing.</div></div>
          ) : (
            <>
              <span className="pb-label">1 · Model class</span>
              <div className="pb-classes">
                {meta.model_classes.map((c) => {
                  const Icon = CLASS_ICON[c.key] || Cpu;
                  return (
                    <button type="button" key={c.key} className={`pb-class ${(node.model_class || 'auto') === c.key ? 'on' : ''}`} onClick={() => set({ model_class: c.key, model: '' })}>
                      <b><Icon size={13} /> {c.label}</b>
                      <span>{c.description}</span>
                    </button>
                  );
                })}
              </div>
              <span className="pb-label" style={{ marginTop: 12 }}>2 · Model</span>
              <select className="pb-select" value={node.model || ''} onChange={(e) => set({ model: e.target.value })}>
                <option value="">{node.model_class === 'auto' || !node.model_class ? 'Auto — balanced default' : `Class default${cls?.default ? ` (${cls.default})` : ''}`}</option>
                {node.model && !chosen && <option value={node.model}>{node.model} (not in list)</option>}
                {classModels.map((m) => <option key={m.id} value={m.id}>{m.id}{m.reasoning ? '  · reasoning' : ''}{m.vision ? '  · vision' : ''}</option>)}
              </select>
              {needsVision && <div className="pb-help">An AI check reads the page image, so only vision-capable models are listed.</div>}
              {meta.models_error && <div className="pb-help" style={{ color: 'var(--warn)' }}>Live model list unavailable — class defaults will be used.</div>}

              <span className="pb-label" style={{ marginTop: 12 }}>3 · Reasoning</span>
              <select className="pb-select" value={canReason ? (node.reasoning_effort || '') : ''} disabled={!canReason} onChange={(e) => set({ reasoning_effort: e.target.value })}>
                {REASONING.map((r) => <option key={r.value || 'default'} value={r.value}>{r.label}</option>)}
              </select>
              <div className="pb-help">
                {!canReason ? `${node.model} has no adjustable reasoning.`
                  : !reasoningKnown ? 'Capability unknown — an unsupported level is swapped automatically.'
                    : 'Higher is more thorough but slower. A level the model does not accept is swapped for the nearest one.'}
              </div>
            </>
          )}
        </Section>

        <Section title="Test on a document" icon={Play}>
          <div style={{ display: 'flex', gap: 8 }}>
            <select className="pb-select" value={testDoc} onChange={(e) => setTestDoc(e.target.value)}>
              <option value="">Choose a processed document…</option>
              {documents.map((d) => <option key={d.id} value={d.id}>{d.filename}{d.doc_type ? ` · ${d.doc_type}` : ''}</option>)}
            </select>
            <button type="button" className="pb-btn" onClick={runTest} disabled={testing} style={{ flexShrink: 0 }}>
              {testing ? <Loader2 size={14} className="pb-spin" /> : <Play size={14} />} Run
            </button>
          </div>
          <div className="pb-help">Runs only this {noun} on the document's saved data. Nothing is changed. Reads: {(zone?.reads || []).map((r) => READS_LABEL[r]).join(', ')}.</div>
          {testResult && <ResultView data={testResult} />}
        </Section>
      </div>
    </>
  );
}

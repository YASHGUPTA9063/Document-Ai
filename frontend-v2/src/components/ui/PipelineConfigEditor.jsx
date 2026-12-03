import { Lock, Cpu, Brain, ScanText, AlertTriangle } from 'lucide-react';

/*
 * Pipeline & Models editor — one row per pipeline step, in the fixed order the
 * workflow runs them. Each row: on/off switch, model picker filtered to models
 * that can do that step's job, and a reasoning level when the model supports it.
 *
 * Used by Settings → Pipeline & Models (saved defaults) and by the Upload page
 * (per-upload choices). It edits only the `steps` map; the caller owns saving.
 *
 * Props:
 *   steps     { [stepKey]: { enabled, model, reasoning_effort, ocr_model } }
 *   onChange  (nextSteps) => void
 *   catalog   GET /settings/pipeline/catalog response
 *   disabled  lock every control (e.g. while uploading)
 */

const REASONING_LABELS = {
  '': 'Default',
  none: 'None',
  minimal: 'Minimal',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
};
// Mistral models differ in which levels they accept (seen live: one takes only
// none/high, another only low/medium/high), and /v1/models does not say which.
// Every level is offered; if a model rejects one, the backend switches to the
// nearest level it accepts and logs it (platform_core/step_options.py).
const REASONING_OFFERED = ['', 'none', 'low', 'medium', 'high'];

function visibleSteps(catalog) {
  if (!catalog) return [];
  const f = catalog.features || {};
  return catalog.steps.filter((s) => !s.feature || f[s.feature]);
}

function findModel(models, id) {
  if (!id) return null;
  return models.find((m) => m.id === id || (m.aliases || []).includes(id)) || null;
}

// The backend only returns Mistral's own families: 'llm' (Large, Medium,
// Small, Ministral, Magistral) and 'ocr' (Mistral OCR). Each step then keeps
// the models that have every capability it needs.
function modelsFor(models, needs) {
  return models.filter((m) => m.family === 'llm' && (needs || []).every((cap) => m.capabilities?.[cap]));
}

function ocrModels(models) {
  return models.filter((m) => m.family === 'ocr');
}

function Switch({ on, onClick, disabled, title }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      title={title}
      onClick={disabled ? undefined : onClick}
      style={{
        all: 'unset', flexShrink: 0,
        width: 36, height: 20, borderRadius: 999, position: 'relative',
        cursor: disabled ? 'not-allowed' : 'pointer',
        background: on ? 'var(--accent)' : 'var(--border)',
        opacity: disabled ? 0.55 : 1,
        transition: 'background 0.15s ease',
      }}
    >
      <span style={{
        position: 'absolute', top: 2, left: on ? 18 : 2,
        width: 16, height: 16, borderRadius: '50%', background: 'white',
        boxShadow: '0 1px 2px rgba(0,0,0,0.25)', transition: 'left 0.15s ease',
      }} />
    </button>
  );
}

const selectStyle = {
  width: '100%', boxSizing: 'border-box',
  padding: '6px 8px', borderRadius: 7,
  border: '1px solid var(--border)', background: 'var(--card-alt)',
  color: 'var(--text)', fontSize: 12,
};

function Field({ icon: Icon, label, hint, children }) {
  return (
    <label style={{ display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 }}>
      <span style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10.5, fontWeight: 700, letterSpacing: '0.04em', textTransform: 'uppercase', color: 'var(--muted)' }}>
        <Icon size={11} /> {label}
      </span>
      {children}
      {hint && <span style={{ fontSize: 10.5, color: 'var(--muted)', lineHeight: 1.35 }}>{hint}</span>}
    </label>
  );
}

function ModelSelect({ value, onChange, options, defaultLabel, disabled, allModels }) {
  // Model list unavailable (e.g. API error) — fall back to typing an id.
  if (!allModels.length) {
    return (
      <input
        style={selectStyle}
        value={value}
        disabled={disabled}
        placeholder={defaultLabel}
        onChange={(e) => onChange(e.target.value.trim())}
      />
    );
  }
  const known = !value || options.some((m) => m.id === value);
  return (
    <select style={selectStyle} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
      <option value="">{defaultLabel}</option>
      {!known && <option value={value}>{value} (not in list)</option>}
      {options.map((m) => (
        <option key={m.id} value={m.id}>
          {m.id}{m.capabilities?.reasoning ? '  · reasoning' : ''}
        </option>
      ))}
    </select>
  );
}

function StepRow({ index, step, cfg, catalog, onPatch, disabled, last }) {
  const models = catalog.models || [];
  const agentDefault = catalog.agent_defaults?.[step.key];
  const enabled = cfg.enabled;
  const off = !enabled;

  const hasModel = Boolean(step.agent_env);
  const llmOptions = hasModel ? modelsFor(models, step.needs) : [];
  const ocrOptions = step.ocr ? ocrModels(models) : [];

  const effectiveModelId = cfg.model || agentDefault?.model || '';
  const effectiveModel = findModel(models, effectiveModelId);
  const reasoningKnown = Boolean(effectiveModel);
  const canReason = reasoningKnown ? Boolean(effectiveModel.capabilities?.reasoning) : true;

  // Keep the stored value valid when the model changes to one without reasoning.
  const setModel = (model) => {
    const next = findModel(models, model || agentDefault?.model || '');
    const patch = { model };
    if (next && !next.capabilities?.reasoning) patch.reasoning_effort = '';
    onPatch(patch);
  };

  const agentMissing = hasModel && agentDefault && !agentDefault.agent_configured;

  // A deprecated model is never offered, but the step's Studio agent (or an
  // older saved choice) may still use one — say so, and name the replacement.
  const deprecated = catalog.deprecated_models || {};
  const depInfo = hasModel && effectiveModelId ? deprecated[effectiveModelId] : null;
  const ocrEffective = step.ocr ? (cfg.ocr_model || catalog.default_ocr_model) : '';
  const ocrDepInfo = ocrEffective ? deprecated[ocrEffective] : null;

  return (
    <div style={{ display: 'flex', gap: 12 }}>
      {/* Rail: step number + connector */}
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', width: 26, flexShrink: 0 }}>
        <div style={{
          width: 26, height: 26, borderRadius: '50%',
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          fontSize: 11, fontWeight: 700,
          background: off ? 'var(--surface)' : 'var(--accent-dim)',
          border: `1.5px solid ${off ? 'var(--border)' : 'var(--accent)'}`,
          color: off ? 'var(--muted)' : 'var(--accent)',
        }}>
          {index + 1}
        </div>
        {!last && <div style={{ flex: 1, width: 2, minHeight: 14, background: off ? 'var(--border)' : 'color-mix(in srgb, var(--accent) 35%, transparent)' }} />}
      </div>

      {/* Card */}
      <div style={{
        flex: 1, minWidth: 0, marginBottom: last ? 0 : 10,
        border: '1px solid var(--border)', borderRadius: 10,
        background: off ? 'transparent' : 'var(--card-alt)',
        padding: '10px 12px',
        opacity: off ? 0.7 : 1,
        transition: 'all 0.15s ease',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text)' }}>{step.label}</span>
              {step.locked && (
                <span title="Required — later steps depend on it" style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 10, fontWeight: 600, color: 'var(--muted)', padding: '1px 6px', borderRadius: 999, border: '1px solid var(--border)' }}>
                  <Lock size={9} /> Required
                </span>
              )}
              {step.kyc_only && (
                <span style={{ fontSize: 10, fontWeight: 600, color: '#0d9488', padding: '1px 6px', borderRadius: 999, border: '1px solid color-mix(in srgb, #0d9488 35%, transparent)' }}>
                  KYC only
                </span>
              )}
              {off && <span style={{ fontSize: 10, fontWeight: 700, color: 'var(--muted)' }}>· Skipped</span>}
            </div>
            <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 2, lineHeight: 1.4 }}>{step.description}</div>
          </div>
          <Switch
            on={enabled}
            disabled={disabled || step.locked}
            title={step.locked ? 'This step cannot be switched off' : (enabled ? 'Switch off' : 'Switch on')}
            onClick={() => onPatch({ enabled: !enabled })}
          />
        </div>

        {agentMissing && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 8, fontSize: 11, color: 'var(--warning, #b45309)' }}>
            <AlertTriangle size={12} /> No agent id configured ({agentDefault.agent_env}) — this step is skipped regardless.
          </div>
        )}

        {[[depInfo, effectiveModelId, cfg.model ? 'selected' : 'default'], [ocrDepInfo, ocrEffective, 'OCR']]
          .filter(([info]) => info)
          .map(([info, id, kind]) => (
            <div key={id} style={{ display: 'flex', alignItems: 'flex-start', gap: 6, marginTop: 8, fontSize: 11, color: 'var(--warning, #b45309)', lineHeight: 1.4 }}>
              <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
              <span>
                The {kind} model <strong>{id}</strong> is deprecated by Mistral
                {info.deprecation ? ` (${String(info.deprecation).slice(0, 10)})` : ''}.
                {info.replacement ? ` Mistral's replacement: ${info.replacement}.` : ''} Pick a current model below.
              </span>
            </div>
          ))}

        {(hasModel || step.ocr) && (
          <div style={{
            display: 'grid', gap: 10, marginTop: 10,
            gridTemplateColumns: step.ocr ? 'repeat(3, minmax(0, 1fr))' : 'repeat(2, minmax(0, 1fr))',
          }}>
            {step.ocr && (
              <Field icon={ScanText} label="OCR model" hint="Reads the text off the page. Only OCR models are listed.">
                <ModelSelect
                  value={cfg.ocr_model || ''}
                  onChange={(v) => onPatch({ ocr_model: v })}
                  options={ocrOptions}
                  allModels={models}
                  defaultLabel={`Default — ${catalog.default_ocr_model}`}
                  disabled={disabled || off}
                />
              </Field>
            )}
            {hasModel && (
              <Field
                icon={Cpu}
                label={step.ocr ? 'Field-mapping model' : 'Model'}
                hint={
                  step.needs?.includes('vision')
                    ? 'Reads the page image — only vision-capable models are listed.'
                    : 'Only models that can do this step are listed.'
                }
              >
                <ModelSelect
                  value={cfg.model || ''}
                  onChange={setModel}
                  options={llmOptions}
                  allModels={models}
                  defaultLabel={`Default — ${agentDefault?.model || 'agent model'}`}
                  disabled={disabled || off}
                />
              </Field>
            )}
            {hasModel && (
              <Field
                icon={Brain}
                label="Reasoning"
                hint={
                  !canReason
                    ? `${effectiveModelId || 'This model'} has no adjustable reasoning.`
                    : !reasoningKnown
                      ? 'Capability unknown for this model — an unsupported level is ignored.'
                      : 'Higher = more thorough but slower. If this model does not accept a level, the nearest one it does is used (shown in the worker log).'
                }
              >
                <select
                  style={selectStyle}
                  value={canReason ? (cfg.reasoning_effort || '') : ''}
                  disabled={disabled || off || !canReason}
                  onChange={(e) => onPatch({ reasoning_effort: e.target.value })}
                >
                  {REASONING_OFFERED.map((v) => (
                    <option key={v || 'default'} value={v}>{REASONING_LABELS[v]}</option>
                  ))}
                  {cfg.reasoning_effort && !REASONING_OFFERED.includes(cfg.reasoning_effort) && (
                    <option value={cfg.reasoning_effort}>{REASONING_LABELS[cfg.reasoning_effort] || cfg.reasoning_effort}</option>
                  )}
                </select>
              </Field>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export function PipelineConfigEditor({ steps, onChange, catalog, disabled = false }) {
  if (!catalog || !steps) return null;
  const list = visibleSteps(catalog);

  const patchStep = (key, patch) => {
    onChange({ ...steps, [key]: { ...steps[key], ...patch } });
  };

  return (
    <div>
      {catalog.models_error && (
        <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', marginBottom: 12, padding: '8px 10px', borderRadius: 8, fontSize: 11.5, border: '1px solid var(--danger-border, #fecaca)', color: 'var(--danger, #dc2626)' }}>
          <AlertTriangle size={13} style={{ flexShrink: 0, marginTop: 1 }} />
          <span>Could not load the model list from Mistral, so model ids can be typed in by hand. ({catalog.models_error})</span>
        </div>
      )}
      {list.map((step, i) => (
        <StepRow
          key={step.key}
          index={i}
          step={step}
          cfg={steps[step.key] || { enabled: true, model: '', reasoning_effort: '', ocr_model: '' }}
          catalog={catalog}
          disabled={disabled}
          last={i === list.length - 1}
          onPatch={(patch) => patchStep(step.key, patch)}
        />
      ))}
    </div>
  );
}

export default PipelineConfigEditor;

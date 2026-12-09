import { useEffect, useState } from 'react';
import { Check, X, Minus, AlertTriangle, ChevronDown, ChevronRight, Sparkles } from 'lucide-react';
import { getCustomChecks } from '../../api/client';
import { KIND, ON_FAIL, SEVERITY } from './constants';

const STATUS = {
  pass:    { icon: Check,         color: 'var(--success)', soft: 'var(--success-dim)', label: 'Passed' },
  fail:    { icon: X,             color: 'var(--danger)',  soft: 'var(--danger-dim)',  label: 'Failed' },
  error:   { icon: AlertTriangle, color: 'var(--warn)',    soft: 'var(--warn-dim)',    label: 'Could not run' },
  skipped: { icon: Minus,         color: 'var(--muted)',   soft: 'var(--card-alt)',    label: 'Skipped' },
};

/**
 * Results of the customer-built checks for one document (Pipeline Builder):
 * custom steps and the customer's validation rules (zone "validation").
 */
export function CustomChecksPanel({ documentId }) {
  const [zones, setZones] = useState([]);
  const [open, setOpen] = useState({});

  useEffect(() => {
    let active = true;
    if (!documentId) return undefined;
    getCustomChecks(documentId)
      .then((d) => { if (active) setZones(d.zones || []); })
      .catch(() => { if (active) setZones([]); });
    return () => { active = false; };
  }, [documentId]);

  const results = zones.flatMap((z) => (z.results || []).map((r) => ({ ...r, zoneDecision: z.decision })));
  if (!documentId || results.length === 0) return null;
  const failed = results.filter((r) => r.status === 'fail' || r.status === 'error').length;
  const hasRules = results.some((r) => r.zone === 'validation');
  const hasSteps = results.some((r) => r.zone !== 'validation');
  const title = hasRules && hasSteps ? 'Custom checks & validation rules' : hasRules ? 'Validation rules' : 'Custom checks';

  return (
    <div style={{ border: '1px solid var(--border)', borderRadius: 12, marginBottom: 14, overflow: 'hidden', background: 'var(--card)' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '10px 14px', background: 'var(--card-alt)', borderBottom: '1px solid var(--border)' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 12, fontWeight: 800, letterSpacing: '0.04em', textTransform: 'uppercase', color: 'var(--text-dim)' }}>
          <Sparkles size={13} color="var(--accent)" /> {title}
        </span>
        <span style={{ fontSize: 11.5, fontWeight: 700, color: failed ? 'var(--danger)' : 'var(--success)' }}>
          {failed ? `${failed} of ${results.length} need attention` : `All ${results.length} passed`}
        </span>
      </div>
      {results.map((r) => {
        const s = STATUS[r.status] || STATUS.skipped;
        const k = KIND[r.kind] || KIND.ai;
        const isRule = r.zone === 'validation';
        const outcome = (isRule ? SEVERITY : ON_FAIL)[r.on_fail];
        const Icon = s.icon;
        const isOpen = open[r.id];
        return (
          <div key={`${r.zone}-${r.id}`} style={{ borderTop: '1px solid var(--border)' }}>
            <button
              type="button"
              onClick={() => setOpen((o) => ({ ...o, [r.id]: !o[r.id] }))}
              style={{ all: 'unset', cursor: 'pointer', boxSizing: 'border-box', width: '100%', display: 'flex', gap: 10, alignItems: 'flex-start', padding: '10px 14px' }}
            >
              <span style={{ width: 24, height: 24, borderRadius: 8, display: 'grid', placeItems: 'center', background: s.soft, color: s.color, flexShrink: 0 }}><Icon size={14} /></span>
              <span style={{ flex: 1, minWidth: 0 }}>
                <span style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--text)' }}>{r.name}</span>
                  {isRule && <span style={{ fontSize: 10, fontWeight: 700, padding: '1px 7px', borderRadius: 999, background: 'var(--card-alt)', color: 'var(--text-dim)', border: '1px solid var(--border)' }}>Validation rule</span>}
                  <span style={{ fontSize: 10, fontWeight: 800, padding: '1px 7px', borderRadius: 999, background: k.soft, color: k.color }}>{k.label}</span>
                  {(r.status === 'fail' || r.status === 'error') && outcome && (
                    <span style={{ fontSize: 10, fontWeight: 700, padding: '1px 7px', borderRadius: 999, background: outcome.soft, color: outcome.color }}>{outcome.short}</span>
                  )}
                </span>
                <span style={{ display: 'block', fontSize: 11.5, color: 'var(--muted)', marginTop: 2 }}>{r.reason}</span>
              </span>
              {(r.items || []).length > 0 && (isOpen ? <ChevronDown size={14} color="var(--muted)" /> : <ChevronRight size={14} color="var(--muted)" />)}
            </button>
            {isOpen && (r.items || []).map((it, i) => (
              <div key={i} style={{ display: 'flex', gap: 8, padding: '6px 14px 6px 48px', fontSize: 11.5, color: 'var(--text-dim)' }}>
                <span style={{ color: it.passed === true ? 'var(--success)' : it.passed === false ? 'var(--danger)' : 'var(--muted)' }}>
                  {it.passed === true ? <Check size={12} /> : it.passed === false ? <X size={12} /> : <Minus size={12} />}
                </span>
                <span><b style={{ color: 'var(--text)' }}>{it.type === 'ai' ? 'AI' : 'Rule'} · {it.label}</b> — {it.reason}</span>
              </div>
            ))}
          </div>
        );
      })}
    </div>
  );
}

import { useEffect, useMemo, useState } from 'react';
import {
  UploadCloud, FileText, X, Layers, Files, CheckCircle2, AlertCircle,
  Trash2, Eye, ShieldCheck, Clock, Sparkles,
} from 'lucide-react';
import { Modal } from '../ui/Modal';
import {
  createTemplateBatch, getTemplateBatch, applyTemplateBatch, deleteTemplateBatch,
} from '../../api/client';
import { normalizeKey, prettyKey, pageRanges } from './templateBatchUtils';

const ACCEPT = '.pdf,.png,.jpg,.jpeg,.webp,.docx';
const MAX_FILES = 20;
const FIELD_TYPES = ['Text', 'Number', 'Date', 'Boolean', 'Array of Text', 'Array of Objects'];

function formatWhen(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toLocaleString(undefined, { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
}

const labelStyle = { display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 };

// ─── Upload modal ────────────────────────────────────────────────────────────

/**
 * Pick one or many sample files and say whether they are related.
 * Related   → everything becomes ONE template.
 * Unrelated → pages are sorted by category; one template per category.
 */
export function BatchUploadModal({ onClose, onCreated, toast }) {
  const [files, setFiles] = useState([]);
  const [related, setRelated] = useState(false);
  const [name, setName] = useState('');
  const [dragOver, setDragOver] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const addFiles = (list) => {
    const incoming = Array.from(list || []);
    setFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}`));
      const merged = [...prev, ...incoming.filter((f) => !seen.has(`${f.name}:${f.size}`))];
      if (merged.length > MAX_FILES) toast?.(`At most ${MAX_FILES} files per upload`, 'warning');
      return merged.slice(0, MAX_FILES);
    });
  };

  const submit = async () => {
    if (!files.length) return;
    setSubmitting(true);
    try {
      const batch = await createTemplateBatch(files, related, name);
      toast?.(`Uploaded ${files.length} file${files.length > 1 ? 's' : ''} — analysing`, 'success');
      onCreated?.(batch);
    } catch (err) {
      toast?.(`Upload failed: ${err.message}`, 'error');
      setSubmitting(false);
    }
  };

  const single = files.length === 1;
  const explain = related
    ? (single
      ? 'The whole file is treated as one kind of document. One template will be created.'
      : 'All files are treated as the same kind of document. They are combined into one template.')
    : (single
      ? 'Each page is sorted by category. Pages about different things (say, a business page and a sports page) become different templates.'
      : 'Pages from all files are sorted by category. Files of the same category are combined into one template; different categories get their own template.');

  return (
    <Modal
      title="Generate Templates from Files"
      subtitle="Upload one or more sample documents. You review the proposed templates before anything is saved."
      onClose={() => !submitting && onClose()}
      footer={
        <div style={{ display: 'flex', gap: 8, width: '100%', justifyContent: 'flex-end' }}>
          <button className="btn btn-ghost btn-sm" onClick={onClose} disabled={submitting}>Cancel</button>
          <button className="btn btn-primary btn-sm" onClick={submit} disabled={submitting || !files.length}
            id="template-batch-upload-btn">
            {submitting ? <><span className="spinner" style={{ marginRight: 6 }} />Uploading…</> : (
              <><Sparkles size={12} /> Analyse {files.length || ''} file{files.length === 1 ? '' : 's'}</>
            )}
          </button>
        </div>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        <label
          className={`verify-dropzone${dragOver ? ' dragover' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => { e.preventDefault(); setDragOver(false); addFiles(e.dataTransfer.files); }}
          style={{ cursor: 'pointer', padding: '22px 16px', textAlign: 'center', display: 'block' }}
        >
          <input type="file" multiple accept={ACCEPT} style={{ display: 'none' }}
            onChange={(e) => { addFiles(e.target.files); e.target.value = ''; }} />
          <UploadCloud size={26} style={{ color: 'var(--accent)' }} />
          <div style={{ fontSize: 13, fontWeight: 600, marginTop: 6 }}>Drop files here or click to browse</div>
          <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 4 }}>
            PDF, PNG, JPG, WEBP or DOCX · up to {MAX_FILES} files · 25 MB each
          </div>
        </label>

        {files.length > 0 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {files.map((f, i) => (
              <div key={`${f.name}-${i}`} style={{
                display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, padding: '6px 10px',
                border: '1px solid var(--border)', borderRadius: 6, background: 'var(--card-alt)',
              }}>
                <FileText size={13} style={{ color: 'var(--muted)', flexShrink: 0 }} />
                <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{f.name}</span>
                <span style={{ color: 'var(--muted)' }}>{(f.size / 1024).toFixed(0)} KB</span>
                <button className="btn btn-ghost btn-sm" style={{ padding: '2px 6px' }} disabled={submitting}
                  onClick={() => setFiles((prev) => prev.filter((_, j) => j !== i))}>
                  <X size={12} />
                </button>
              </div>
            ))}
          </div>
        )}

        <div style={{ border: '1px solid var(--border)', borderRadius: 8, padding: 12 }}>
          <label style={{ display: 'flex', alignItems: 'flex-start', gap: 10, cursor: 'pointer' }}>
            <input type="checkbox" checked={related} onChange={(e) => setRelated(e.target.checked)}
              style={{ marginTop: 3 }} id="template-batch-related" />
            <div>
              <div style={{ fontSize: 13, fontWeight: 600 }}>
                {single || files.length === 0
                  ? 'This document contains related content (one kind of document)'
                  : 'All these documents are related (the same kind of document)'}
              </div>
              <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4, lineHeight: 1.5 }}>{explain}</div>
            </div>
          </label>
        </div>

        {related && (
          <div>
            <label style={labelStyle}>Template name <span style={{ color: 'var(--muted)', fontWeight: 400 }}>(optional — the AI suggests one if left empty)</span></label>
            <input className="styled-input" value={name} onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Invoice, Match Report" />
          </div>
        )}
      </div>
    </Modal>
  );
}

// ─── Upload folders (one per upload) ─────────────────────────────────────────

const STATUS_BADGE = {
  processing: { cls: 'badge badge-blue', text: 'Analysing' },
  ready: { cls: 'badge badge-yellow', text: 'Ready for review' },
  applied: { cls: 'badge badge-green', text: 'Saved' },
  failed: { cls: 'badge badge-red', text: 'Failed' },
};

function folderCardStyle(selected) {
  return {
    minWidth: 250, maxWidth: 290, padding: 12, flexShrink: 0,
    display: 'flex', flexDirection: 'column', gap: 8,
    borderColor: selected ? 'var(--accent)' : undefined,
    boxShadow: selected ? '0 0 0 2px var(--accent-dim, rgba(249,115,22,0.25))' : undefined,
  };
}

/**
 * The folder bar: "All templates" (what the pipeline uses) followed by one
 * folder per upload, newest first. A saved upload is clickable and opens its
 * own templates; one still analysing / awaiting review shows its status.
 */
export function UploadFolders({ batches, activeCount, selected, onSelect, onReview, onDelete }) {
  return (
    <div style={{ marginBottom: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, fontWeight: 700,
        color: 'var(--text-dim)', marginBottom: 8, textTransform: 'uppercase', letterSpacing: 0.4 }}>
        <Clock size={12} /> Template folders
      </div>
      <div style={{ display: 'flex', gap: 10, overflowX: 'auto', paddingBottom: 4 }}>
        <div className="card" onClick={() => onSelect(null)} role="button"
          style={{ ...folderCardStyle(selected === null), cursor: 'pointer', minWidth: 210 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span style={{ fontSize: 12, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <ShieldCheck size={13} style={{ color: 'var(--success)' }} /> All templates
            </span>
          </div>
          <div style={{ fontSize: 11, color: 'var(--muted)', lineHeight: 1.5 }}>
            The {activeCount} template{activeCount === 1 ? '' : 's'} the pipeline uses for real documents — one per document type.
          </div>
        </div>

        {(batches || []).map((b) => {
          const badge = STATUS_BADGE[b.status] || STATUS_BADGE.processing;
          const fileNames = (b.files || []).map((f) => f.filename);
          const busy = b.status === 'processing';
          const saved = b.status === 'applied' && b.templates;
          const isSelected = selected === b.id;
          const chips = saved
            ? Object.entries(b.templates).map(([key, t]) => ({ key, name: t.name || prettyKey(key), active: t.active }))
            : (b.groups || []).map((g) => ({ key: g.key, name: g.name || prettyKey(g.key) }));
          return (
            <div key={b.id} className="card" role={saved ? 'button' : undefined}
              onClick={saved ? () => onSelect(isSelected ? null : b.id) : undefined}
              style={{ ...folderCardStyle(isSelected), cursor: saved ? 'pointer' : 'default' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                <span style={{ fontSize: 12, fontWeight: 700 }}>{formatWhen(b.created_at)}</span>
                <span className={badge.cls}>
                  {busy && <span className="spinner" style={{ width: 9, height: 9, marginRight: 4 }} />}
                  {badge.text}
                </span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--muted)', display: 'flex', alignItems: 'center', gap: 6 }}>
                {b.related ? <Layers size={11} /> : <Files size={11} />}
                {fileNames.length} file{fileNames.length === 1 ? '' : 's'} · {b.related ? 'related → one template' : 'sorted by category'}
              </div>
              <div title={fileNames.join('\n')} style={{ fontSize: 11, color: 'var(--text-dim)',
                overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {fileNames.slice(0, 2).join(', ')}{fileNames.length > 2 ? ` +${fileNames.length - 2} more` : ''}
              </div>

              {busy && <div style={{ fontSize: 11, color: 'var(--accent)' }}>{b.progress?.message || 'Working…'}</div>}
              {b.status === 'failed' && (
                <div style={{ fontSize: 11, color: 'var(--danger)', lineHeight: 1.4, wordBreak: 'break-word' }}>{b.error}</div>
              )}
              {b.status === 'applied' && !b.templates && (
                <div style={{ fontSize: 11, color: 'var(--muted)' }}>Saved before folders existed — its templates are under All templates.</div>
              )}

              {chips.length > 0 && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {chips.map((t) => (
                    <span key={t.key} className={`badge ${t.active ? 'badge-green' : 'badge-gray'}`}
                      title={saved ? (t.active ? 'Used by the pipeline' : 'Kept in this folder only') : 'Proposed'}
                      style={{ display: 'inline-flex', alignItems: 'center', gap: 3 }}>
                      {t.active && <CheckCircle2 size={9} />}{t.name}
                    </span>
                  ))}
                </div>
              )}

              <div style={{ display: 'flex', gap: 6, marginTop: 'auto' }}>
                {b.status === 'ready' && (
                  <button className="btn btn-primary btn-sm" style={{ flex: 1 }}
                    onClick={(e) => { e.stopPropagation(); onReview(b.id); }}>
                    <Eye size={12} /> Review &amp; save
                  </button>
                )}
                {saved && (
                  <span style={{ fontSize: 11, color: isSelected ? 'var(--accent)' : 'var(--muted)', alignSelf: 'center', flex: 1 }}>
                    {isSelected ? 'Open ▸' : 'Click to open'}
                  </span>
                )}
                {!busy && (
                  <button className="btn btn-ghost btn-sm"
                    onClick={(e) => { e.stopPropagation(); onDelete(b); }}
                    title={b.status === 'applied' ? 'Delete this folder and its templates' : 'Discard this upload'}>
                    <Trash2 size={12} />
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ─── One upload's folder ─────────────────────────────────────────────────────

/**
 * The templates one upload produced, in their own tabs. Read-only: a folder
 * keeps exactly what was saved from that upload. "Use in pipeline" makes a
 * template the active one for its document type.
 */
export function FolderView({ batch, onActivate }) {
  const keys = Object.keys(batch.templates || {});
  const [tab, setTab] = useState(keys[0]);
  const [busy, setBusy] = useState(false);
  const current = keys.includes(tab) ? tab : keys[0];
  const tpl = batch.templates[current];
  if (!tpl) return null;

  const activate = async () => {
    if (tpl.active_elsewhere && !window.confirm(
      `Another “${tpl.name || prettyKey(current)}” template is in use by the pipeline. Replace it with this upload's version?`)) return;
    setBusy(true);
    try { await onActivate(batch.id, current); } finally { setBusy(false); }
  };

  return (
    <div>
      <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 10 }}>
        <Files size={12} style={{ verticalAlign: -2 }} /> Folder: upload of {formatWhen(batch.created_at)} ·{' '}
        {batch.files.length} file{batch.files.length === 1 ? '' : 's'} · {keys.length} template{keys.length === 1 ? '' : 's'}
      </div>

      <div className="tabs">
        {keys.map((k) => (
          <button key={k} className={`tab${k === current ? ' active' : ''}`} onClick={() => setTab(k)}>
            {batch.templates[k].name || prettyKey(k)}
            {batch.templates[k].active && <CheckCircle2 size={11} style={{ marginLeft: 5, color: 'var(--success)', verticalAlign: -1 }} />}
          </button>
        ))}
      </div>

      <div className="card" style={{ padding: '12px 14px', margin: '14px 0', display: 'flex', alignItems: 'center',
        gap: 10, flexWrap: 'wrap', fontSize: 12 }}>
        {tpl.active ? (
          <span className="badge badge-green"><CheckCircle2 size={10} style={{ verticalAlign: -1 }} /> Used by the pipeline</span>
        ) : (
          <>
            <span className="badge badge-gray">Kept in this folder only</span>
            <span style={{ color: 'var(--muted)' }}>
              {tpl.active_elsewhere ? 'Another upload’s version of this type is in use.' : 'Not used for real documents yet.'}
            </span>
            <button className="btn btn-primary btn-sm" onClick={activate} disabled={busy}>
              {busy ? <span className="spinner" /> : <CheckCircle2 size={12} />} Use in pipeline
            </button>
          </>
        )}
        <span style={{ flex: 1 }} />
        <span style={{ color: 'var(--text-dim)', display: 'inline-flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          Built from:
          {(tpl.sources || []).map((s, i) => (
            <span key={`${s.filename}-${i}`} className="badge badge-gray">
              {s.filename}{s.page_count > 1 ? ` · p. ${pageRanges(s.pages)}` : ''}
            </span>
          ))}
        </span>
      </div>

      {tpl.description && <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 10 }}>{tpl.description}</div>}

      <div className="card" style={{ padding: 0 }}>
        <div className="table-wrap">
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
            <thead>
              <tr style={{ background: 'var(--card-alt)' }}>
                <th style={{ padding: '10px 14px', textAlign: 'left' }}>Field name / key</th>
                <th style={{ padding: '10px 14px', textAlign: 'left' }}>Type</th>
                <th style={{ padding: '10px 14px', textAlign: 'left' }}>Description</th>
                <th style={{ padding: '10px 14px', textAlign: 'center' }}>Required</th>
              </tr>
            </thead>
            <tbody>
              {tpl.fields.map((f) => (
                <tr key={f.key} style={{ borderTop: '1px solid var(--border)' }}>
                  <td style={{ padding: '10px 14px' }}>
                    <div style={{ fontWeight: 600 }}>{f.label}</div>
                    <code style={{ fontSize: 10, color: 'var(--muted)' }}>{f.key}</code>
                  </td>
                  <td style={{ padding: '10px 14px' }}><span className="badge badge-gray">{f.type}</span></td>
                  <td style={{ padding: '10px 14px', color: 'var(--text-dim)' }}>{f.description || '—'}</td>
                  <td style={{ padding: '10px 14px', textAlign: 'center' }}>
                    <span className={`badge ${f.required ? 'badge-green' : 'badge-gray'}`}>{f.required ? 'Yes' : 'No'}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 8 }}>
        A folder keeps exactly what was saved from this upload. To fine-tune fields for processing, use the template under <b>All templates</b>.
      </div>
    </div>
  );
}

// ─── Review modal ────────────────────────────────────────────────────────────

/**
 * Shows each proposed template: where its pages came from, its fields, and
 * whether it creates a new template or merges into an existing one. The
 * customer can rename, drop groups, edit fields, then save.
 */
export function BatchReviewModal({ batchId, templates, onClose, onApplied, toast }) {
  const [batch, setBatch] = useState(null);
  const [drafts, setDrafts] = useState([]);
  const [saving, setSaving] = useState(false);
  const [discarding, setDiscarding] = useState(false);

  useEffect(() => {
    let alive = true;
    getTemplateBatch(batchId)
      .then((b) => {
        if (!alive) return;
        setBatch(b);
        setDrafts((b.groups || []).map((g) => ({
          group_id: g.group_id,
          include: !g.error && (g.fields || []).length > 0,
          name: g.name || prettyKey(g.key),
          fields: (g.fields || []).map((f) => ({ ...f })),
          is_kyc: !!g.is_kyc,
          use_vlm: !!g.use_vlm,
          use_in_pipeline: null, // null = automatic: on unless this type is already active
        })));
      })
      .catch((err) => { toast?.(`Could not load upload: ${err.message}`, 'error'); onClose(); });
    return () => { alive = false; };
  }, [batchId]); // eslint-disable-line react-hooks/exhaustive-deps

  const update = (i, patch) => setDrafts((prev) => prev.map((d, j) => (j === i ? { ...d, ...patch } : d)));
  const updateField = (i, k, patch) => setDrafts((prev) => prev.map((d, j) => (
    j === i ? { ...d, fields: d.fields.map((f, m) => (m === k ? { ...f, ...patch } : f)) } : d
  )));
  const removeField = (i, k) => setDrafts((prev) => prev.map((d, j) => (
    j === i ? { ...d, fields: d.fields.filter((_, m) => m !== k) } : d
  )));

  // Which included drafts end up in the same template (same name).
  const nameCounts = useMemo(() => {
    const c = {};
    drafts.filter((d) => d.include).forEach((d) => { const k = normalizeKey(d.name); c[k] = (c[k] || 0) + 1; });
    return c;
  }, [drafts]);

  const included = drafts.filter((d) => d.include);
  const problems = included.filter((d) => !normalizeKey(d.name) || d.fields.length === 0);

  const save = async () => {
    setSaving(true);
    try {
      const res = await applyTemplateBatch(batchId, drafts.map(({ use_in_pipeline: u, ...d }) => (
        u === null ? d : { ...d, use_in_pipeline: u })));
      const live = res.applied.filter((a) => a.action === 'activated').length;
      toast?.(`Saved ${res.applied.length} template${res.applied.length === 1 ? '' : 's'} to this upload's folder`
        + (live ? ` · ${live} now used by the pipeline` : ''), 'success');
      onApplied?.(res);
    } catch (err) {
      toast?.(`Save failed: ${err.message}`, 'error');
      setSaving(false);
    }
  };

  const discard = async () => {
    if (!window.confirm('Discard this upload? Nothing will be saved.')) return;
    setDiscarding(true);
    try {
      await deleteTemplateBatch(batchId);
      onApplied?.(null);
    } catch (err) {
      toast?.(`Discard failed: ${err.message}`, 'error');
      setDiscarding(false);
    }
  };

  const busy = saving || discarding;

  return (
    <Modal
      wide
      title="Review Proposed Templates"
      subtitle={batch ? `${formatWhen(batch.created_at)} · ${batch.files.length} file${batch.files.length === 1 ? '' : 's'} · ${batch.related ? 'related (one template)' : 'sorted by category'}` : 'Loading…'}
      onClose={() => !busy && onClose()}
      footer={
        <div style={{ display: 'flex', gap: 8, width: '100%', alignItems: 'center' }}>
          <button className="btn btn-danger btn-sm" onClick={discard} disabled={busy || !batch}>
            <Trash2 size={12} /> Discard upload
          </button>
          <span style={{ flex: 1 }} />
          <button className="btn btn-ghost btn-sm" onClick={onClose} disabled={busy}>Later</button>
          <button className="btn btn-primary btn-sm" onClick={save}
            disabled={busy || !included.length || problems.length > 0} id="template-batch-save-btn">
            {saving ? <><span className="spinner" style={{ marginRight: 6 }} />Saving…</>
              : <><CheckCircle2 size={12} /> Save {included.length} template{included.length === 1 ? '' : 's'}</>}
          </button>
        </div>
      }
    >
      {!batch ? (
        <div className="skeleton" style={{ height: 200 }} />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          {batch.files.some((f) => f.error) && (
            <div style={{ fontSize: 12, color: 'var(--warning, #d97706)', display: 'flex', flexDirection: 'column', gap: 4 }}>
              {batch.files.filter((f) => f.error).map((f) => (
                <div key={f.file_id}><AlertCircle size={12} style={{ verticalAlign: -2 }} /> <b>{f.filename}</b>: {f.error}</div>
              ))}
            </div>
          )}

          {drafts.map((d, i) => {
            const g = batch.groups[i];
            const key = normalizeKey(d.name);
            const existing = !!templates?.[key];
            const usePipeline = d.use_in_pipeline ?? !existing;
            const combined = d.include && nameCounts[key] > 1;
            return (
              <div key={d.group_id} className="card" style={{ padding: 14, opacity: d.include ? 1 : 0.55 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <input type="checkbox" checked={d.include} onChange={(e) => update(i, { include: e.target.checked })}
                    title="Include this template" />
                  <input className="styled-input" value={d.name} onChange={(e) => update(i, { name: e.target.value })}
                    style={{ flex: '1 1 220px', fontWeight: 600 }} disabled={!d.include} />
                  {existing ? (
                    <span className="badge badge-purple" title="This document type already has an active template from another upload or made by hand">
                      “{prettyKey(key)}” already active elsewhere
                    </span>
                  ) : (
                    <span className="badge badge-green"><Sparkles size={10} style={{ verticalAlign: -1 }} /> New type</span>
                  )}
                  <span className="badge badge-gray" title="Fields in this template">
                    {d.fields.length} field{d.fields.length === 1 ? '' : 's'}
                  </span>
                  {combined && <span className="badge badge-yellow">Combined with another group of the same name</span>}
                </div>

                {g.description && <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 8 }}>{g.description}</div>}

                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
                  {g.sources.map((s) => (
                    <span key={s.file_id} className="badge badge-gray" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                      <FileText size={10} /> {s.filename}
                      {s.page_count > 1 && <span style={{ opacity: 0.75 }}> · p. {pageRanges(s.pages)}</span>}
                    </span>
                  ))}
                  <span style={{ fontSize: 11, color: 'var(--muted)', alignSelf: 'center' }}>
                    {g.sample_count} sample{g.sample_count === 1 ? '' : 's'} · {g.page_count} page{g.page_count === 1 ? '' : 's'}
                  </span>
                </div>

                {g.error && (
                  <div style={{ fontSize: 12, color: 'var(--danger)', marginTop: 8 }}>
                    <AlertCircle size={12} style={{ verticalAlign: -2 }} /> {g.error}
                  </div>
                )}

                {d.include && (
                  <>
                    <div style={{ display: 'flex', gap: 16, marginTop: 10, fontSize: 12, flexWrap: 'wrap' }}>
                      <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', cursor: 'pointer', fontWeight: 600 }}
                        title={existing ? 'Replace the active template of this type with this one' : 'Use this template for real documents'}>
                        <input type="checkbox" checked={usePipeline}
                          onChange={(e) => update(i, { use_in_pipeline: e.target.checked })} />
                        <CheckCircle2 size={12} /> {existing ? 'Use in pipeline (replaces the active one)' : 'Use in pipeline'}
                      </label>
                      <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
                        <input type="checkbox" checked={d.is_kyc} onChange={(e) => update(i, { is_kyc: e.target.checked })} />
                        <ShieldCheck size={12} /> KYC document (crop photo &amp; signature)
                      </label>
                      <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', cursor: 'pointer' }}>
                        <input type="checkbox" checked={d.use_vlm} onChange={(e) => update(i, { use_vlm: e.target.checked })} />
                        <Eye size={12} /> Custom extraction (VLM)
                      </label>
                    </div>

                    <div className="table-wrap" style={{ marginTop: 10 }}>
                      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                        <thead>
                          <tr style={{ background: 'var(--card-alt)' }}>
                            <th style={{ padding: '6px 8px', textAlign: 'left' }}>Field</th>
                            <th style={{ padding: '6px 8px', textAlign: 'left', width: 150 }}>Type</th>
                            <th style={{ padding: '6px 8px', textAlign: 'center', width: 70 }}>Required</th>
                            <th style={{ padding: '6px 8px', width: 36 }} />
                          </tr>
                        </thead>
                        <tbody>
                          {d.fields.map((f, k) => {
                                            return (
                              <tr key={`${f.key}-${k}`} style={{ borderTop: '1px solid var(--border)' }}>
                                <td style={{ padding: '6px 8px' }} title={f.description}>
                                  <input className="styled-input" value={f.label}
                                    onChange={(e) => updateField(i, k, { label: e.target.value })}
                                    style={{ padding: '4px 8px', fontSize: 12 }} />
                                  <div style={{ fontSize: 10, color: 'var(--muted)', marginTop: 2 }}>
                                    <code>{f.key}</code>
                                  </div>
                                </td>
                                <td style={{ padding: '6px 8px' }}>
                                  <select className="styled-input" value={f.type}
                                    onChange={(e) => updateField(i, k, { type: e.target.value })}
                                    style={{ padding: '4px 6px', fontSize: 12 }}>
                                    {[...new Set([...FIELD_TYPES, f.type])].map((t) => <option key={t} value={t}>{t}</option>)}
                                  </select>
                                </td>
                                <td style={{ padding: '6px 8px', textAlign: 'center' }}>
                                  <input type="checkbox" checked={!!f.required}
                                    onChange={(e) => updateField(i, k, { required: e.target.checked })} />
                                </td>
                                <td style={{ padding: '6px 8px' }}>
                                  <button className="btn btn-ghost btn-sm" style={{ padding: '2px 6px' }}
                                    onClick={() => removeField(i, k)} title="Remove field"><X size={11} /></button>
                                </td>
                              </tr>
                            );
                          })}
                          {d.fields.length === 0 && (
                            <tr><td colSpan={4} style={{ padding: 12, textAlign: 'center', color: 'var(--danger)' }}>
                              No fields — untick this template or add fields after saving.
                            </td></tr>
                          )}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </div>
      )}
    </Modal>
  );
}

// ─── "Built from" panel for one template tab ─────────────────────────────────

/** Lists the sample files this template was generated from, across uploads. */
export function TemplateSources({ template }) {
  const sources = (template && !Array.isArray(template) && template.sources) || [];
  if (!sources.length) return null;
  return (
    <div className="card" style={{ padding: '10px 14px', marginBottom: 14, display: 'flex', gap: 8,
      alignItems: 'center', flexWrap: 'wrap', fontSize: 12 }}>
      <span style={{ fontWeight: 600, color: 'var(--text-dim)', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
        <Files size={12} /> Built from {sources.length} sample file{sources.length === 1 ? '' : 's'}:
      </span>
      {sources.map((s, i) => (
        <span key={`${s.batch_id}-${s.filename}-${i}`} className="badge badge-gray"
          title={`Uploaded ${formatWhen(s.added_at)}`}>
          {s.filename}{s.page_count > 1 ? ` · p. ${pageRanges(s.pages)}` : ''}
        </span>
      ))}
    </div>
  );
}

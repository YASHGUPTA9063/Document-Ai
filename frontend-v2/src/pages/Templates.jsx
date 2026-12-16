import { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import { 
  FileCode, Plus, RotateCcw, Edit2, Trash2, Calendar, 
  Type, Hash, ToggleLeft, List, Table, Check, X, Search, 
  AlertCircle, CheckCircle2, ChevronRight, Image, ShieldCheck,
  Crop, Eye, Files
} from 'lucide-react';
import { Modal } from '../components/ui/Modal';
import { RegionSelector } from '../components/ui/RegionSelector';
import { useApp } from '../store/AppStore';
import {
  getTemplates, saveTemplates, generateTemplateFromSample, deleteTemplate,
  listTemplateBatches, deleteTemplateBatch, activateBatchTemplate,
} from '../api/client';
import {
  BatchUploadModal, BatchReviewModal, UploadFolders, FolderView, TemplateSources,
} from '../components/templates/TemplateBatches';

// The single-sample "Create Template" flow is hidden: templates are made with
// "Generate from Files". Its modal, handlers and the /templates/generate API
// are left in place — set this to true to bring the button back.
const SHOW_SINGLE_SAMPLE_CREATE = false;

const DEFAULT_TEMPLATES = {};

const TYPE_ICONS = {
  'Text': Type,
  'Number': Hash,
  'Date': Calendar,
  'Boolean': ToggleLeft,
  'Array of Text': List,
  'Array of Objects': Table,
  'Image': Image
};

export function Templates() {
  const { toast, fieldHighlightThreshold } = useApp();
  const [activeTab, setActiveTab] = useState('');
  const [templates, setTemplates] = useState(DEFAULT_TEMPLATES);
  const [loading, setLoading] = useState(true);

  const [searchQuery, setSearchQuery] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [editingField, setEditingField] = useState(null); // null means adding a new field
  const [formData, setFormData] = useState({
    key: '',
    label: '',
    type: 'Text',
    required: false,
    use_vlm: false,
    description: '',
    confidence_threshold: '',
    weight: 80
  });

  const [createTemplateModalOpen, setCreateTemplateModalOpen] = useState(false);
  const [newTemplateName, setNewTemplateName] = useState('');
  const [isKycTemplate, setIsKycTemplate] = useState(false);
  const [isVlmTemplate, setIsVlmTemplate] = useState(false);
  const [sampleFile, setSampleFile] = useState(null);
  const [generatingTemplate, setGeneratingTemplate] = useState(false);
  const [createKycRegions, setCreateKycRegions] = useState({ signature: null, photo: null });

  // Redrawing the photo / signature regions of an existing KYC template.
  const [regionsModalOpen, setRegionsModalOpen] = useState(false);
  const [regionsSample, setRegionsSample] = useState(null);
  const [regionsDraft, setRegionsDraft] = useState({ signature: null, photo: null });
  const [savingRegions, setSavingRegions] = useState(false);

  // Generate-from-files: upload history slots, the upload modal, the review modal
  const [batches, setBatches] = useState([]);
  const [batchUploadOpen, setBatchUploadOpen] = useState(false);
  const [reviewBatchId, setReviewBatchId] = useState(null);
  // Which folder is open: null = All templates, else an upload's batch id
  const [folderId, setFolderId] = useState(null);

  const regionsPreviewUrl = useMemo(
    () => (regionsSample ? URL.createObjectURL(regionsSample) : null),
    [regionsSample],
  );
  useEffect(() => () => { if (regionsPreviewUrl) URL.revokeObjectURL(regionsPreviewUrl); }, [regionsPreviewUrl]);

  // Preview URL for the sample file (only for images)
  const samplePreviewUrl = useMemo(() => {
    if (!sampleFile) return null;
    const imageTypes = ['image/png', 'image/jpeg', 'image/jpg', 'image/webp'];
    if (imageTypes.includes(sampleFile.type)) {
      return URL.createObjectURL(sampleFile);
    }
    return null;
  }, [sampleFile]);

  // Cleanup preview URL on unmount or change
  useEffect(() => {
    return () => {
      if (samplePreviewUrl) URL.revokeObjectURL(samplePreviewUrl);
    };
  }, [samplePreviewUrl]);

  useEffect(() => {
    getTemplates()
      .then(data => {
        const loadedTemplates = data || DEFAULT_TEMPLATES;
        setTemplates(loadedTemplates);
        const keys = Object.keys(loadedTemplates);
        if (keys.length > 0) {
          if (!activeTab || !loadedTemplates[activeTab]) {
            setActiveTab(keys[0]);
          }
        } else {
          setActiveTab('');
        }
      })
      .catch(err => {
        toast('Failed to load templates: ' + err.message, 'error');
      })
      .finally(() => {
        setLoading(false);
      });
  }, [toast, activeTab]);

  const reloadTemplates = useCallback(async () => {
    try {
      setTemplates((await getTemplates()) || {});
    } catch (err) {
      toast('Failed to reload templates: ' + err.message, 'error');
    }
  }, [toast]);

  // Last-seen status per upload, so a finished analysis is announced once.
  const batchStatusRef = useRef({});

  const refreshBatches = useCallback(async () => {
    let list;
    try {
      list = await listTemplateBatches();
    } catch {
      return; // history is secondary; the page works without it
    }
    list.forEach((b) => {
      const was = batchStatusRef.current[b.id];
      if (was === 'processing' && b.status === 'ready') {
        toast(`Upload analysed — ${b.groups.length} template${b.groups.length === 1 ? '' : 's'} ready for review`, 'success');
      } else if (was === 'processing' && b.status === 'failed') {
        toast(`Template upload failed: ${b.error}`, 'error');
      }
    });
    batchStatusRef.current = Object.fromEntries(list.map((b) => [b.id, b.status]));
    setBatches(list);
  }, [toast]);

  useEffect(() => {
    listTemplateBatches()
      .then((list) => {
        batchStatusRef.current = Object.fromEntries(list.map((b) => [b.id, b.status]));
        setBatches(list);
      })
      .catch(() => {});
  }, []);

  // Poll only while an upload is still being analysed.
  const anyProcessing = batches.some((b) => b.status === 'processing');
  useEffect(() => {
    if (!anyProcessing) return undefined;
    const t = setInterval(refreshBatches, 3000);
    return () => clearInterval(t);
  }, [anyProcessing, refreshBatches]);

  const handleBatchCreated = (batch) => {
    setBatchUploadOpen(false);
    batchStatusRef.current[batch.id] = batch.status;
    setBatches((prev) => [batch, ...prev.filter((b) => b.id !== batch.id)]);
  };

  const handleBatchApplied = async (res) => {
    setReviewBatchId(null);
    await Promise.all([reloadTemplates(), refreshBatches()]);
    // Open the upload's own folder so the customer sees what was just saved.
    setFolderId(res?.batch?.id || null);
  };

  const handleActivate = async (batchId, key) => {
    try {
      const updated = await activateBatchTemplate(batchId, key);
      await Promise.all([reloadTemplates(), refreshBatches()]);
      const name = updated.templates?.[key]?.name || key;
      toast(`“${name}” from this upload is now used by the pipeline`, 'success');
    } catch (err) {
      toast('Could not activate: ' + err.message, 'error');
    }
  };

  const handleDeleteBatch = async (batch) => {
    let msg = 'Discard this upload? Nothing from it has been saved.';
    if (batch.status === 'applied') {
      const tpls = Object.entries(batch.templates || {});
      const names = tpls.map(([k, t]) => t.name || k);
      const live = tpls.filter(([, t]) => t.active).map(([k, t]) => t.name || k);
      msg = `Delete this upload folder and everything in it?\n\n`
        + (names.length ? `Templates deleted: ${names.join(', ')}\n` : '')
        + (live.length
          ? `In use by the pipeline — also removed: ${live.join(', ')}\n`
            + 'Documents of these types will no longer use a template until you create or activate another.\n'
          : '')
        + '\nThis cannot be undone.';
    }
    if (!window.confirm(msg)) return;
    try {
      const res = await deleteTemplateBatch(batch.id);
      setBatches((prev) => prev.filter((b) => b.id !== batch.id));
      if (folderId === batch.id) setFolderId(null);
      if (res?.removed_templates?.length) {
        await reloadTemplates();
        const pretty = res.removed_templates.map((k) => batch.templates?.[k]?.name || k);
        toast(`Folder deleted · removed from the pipeline: ${pretty.join(', ')}`, 'success');
      } else {
        toast('Folder deleted', 'success');
      }
    } catch (err) {
      toast('Could not remove upload: ' + err.message, 'error');
    }
  };

  const currentFields = useMemo(() => {
    const t = templates[activeTab];
    if (!t) return [];
    // Handle both old (list) and new ({fields, is_kyc}) formats
    if (Array.isArray(t)) return t;
    return t.fields || [];
  }, [templates, activeTab]);

  const isActiveKyc = useMemo(() => {
    const t = templates[activeTab];
    if (!t || Array.isArray(t)) return false;
    return t.is_kyc === true;
  }, [templates, activeTab]);

  const isActiveVlm = useMemo(() => {
    const t = templates[activeTab];
    if (!t || Array.isArray(t)) return false;
    return t.use_vlm === true;
  }, [templates, activeTab]);

  const handleToggleTemplateVlm = async () => {
    if (!activeTab) return;
    const existingTemplate = templates[activeTab];
    const templateMeta = (existingTemplate && !Array.isArray(existingTemplate)) ? existingTemplate : { fields: currentFields };
    const newVlmState = !isActiveVlm;
    const updatedTemplates = { ...templates, [activeTab]: { ...templateMeta, use_vlm: newVlmState } };
    
    try {
      setTemplates(updatedTemplates);
      await saveTemplates(updatedTemplates);
      toast(`VLM Extraction ${newVlmState ? 'enabled' : 'disabled'} for active template ✓`, 'success');
    } catch (err) {
      toast(`Failed to update VLM template setting: ${err.message}`, 'error');
    }
  };

  const filteredFields = useMemo(() => {
    const q = searchQuery.toLowerCase().trim();
    if (!q) return currentFields;
    return currentFields.filter(f => 
      f.key.toLowerCase().includes(q) || 
      f.label.toLowerCase().includes(q) || 
      f.description.toLowerCase().includes(q)
    );
  }, [currentFields, searchQuery]);

  const requiredCount = useMemo(() => {
    return currentFields.filter(f => f.required).length;
  }, [currentFields]);

  const handleOpenAddModal = () => {
    setEditingField(null);
    setFormData({
      key: '',
      label: '',
      type: 'Text',
      required: false,
      use_vlm: false,
      description: '',
      confidence_threshold: '',
      weight: 80
    });
    setModalOpen(true);
  };

  const handleOpenEditModal = (field) => {
    setEditingField(field);
    setFormData({
      key: field.key,
      label: field.label,
      type: field.type,
      required: field.required,
      use_vlm: field.use_vlm === true,
      description: field.description || '',
      confidence_threshold: field.confidence_threshold !== undefined && field.confidence_threshold !== null ? field.confidence_threshold : '',
      weight: field.weight !== undefined && field.weight !== null ? field.weight : 80
    });
    setModalOpen(true);
  };

  const handleDeleteField = async (fieldKey) => {
    if (window.confirm(`Are you sure you want to delete the field "${fieldKey}"?`)) {
      const updatedList = currentFields.filter(f => f.key !== fieldKey);
      // Preserve template metadata (is_kyc flag) when updating fields
      const existingTemplate = templates[activeTab];
      const templateMeta = (existingTemplate && !Array.isArray(existingTemplate)) ? existingTemplate : {};
      const updatedTemplates = { ...templates, [activeTab]: { ...templateMeta, fields: updatedList } };
      
      try {
        setTemplates(updatedTemplates);
        await saveTemplates(updatedTemplates);
        toast(`Field "${fieldKey}" deleted successfully ✓`, 'info');
      } catch (err) {
        toast(`Failed to delete field: ${err.message}`, 'error');
      }
    }
  };

  const handleDeleteTemplate = async () => {
    if (!activeTab) return;
    if (window.confirm(`Are you sure you want to delete the entire "${activeTab.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')}" template? This cannot be undone.`)) {
      try {
        await deleteTemplate(activeTab);
        toast(`Template deleted successfully ✓`, 'info');
        const data = await getTemplates();
        const loadedTemplates = data || {};
        setTemplates(loadedTemplates);
        const keys = Object.keys(loadedTemplates);
        if (keys.length > 0) {
          setActiveTab(keys[0]);
        } else {
          setActiveTab('');
        }
      } catch (err) {
        toast(`Failed to delete template: ${err.message}`, 'error');
      }
    }
  };



  const handleOpenRegions = () => {
    const tpl = templates[activeTab];
    const boxes = (tpl && !Array.isArray(tpl) && tpl.kyc_boxes) || {};
    setRegionsDraft({ signature: boxes.signature || null, photo: boxes.photo || null });
    setRegionsSample(null);
    setRegionsModalOpen(true);
  };

  const handleSaveRegions = async () => {
    if (!activeTab) return;
    const existing = templates[activeTab];
    const templateMeta = (existing && !Array.isArray(existing)) ? existing : { fields: currentFields };
    const kycBoxes = {};
    if (regionsDraft.signature) kycBoxes.signature = regionsDraft.signature;
    if (regionsDraft.photo) kycBoxes.photo = regionsDraft.photo;
    const { kyc_boxes: _old, ...rest } = templateMeta; // eslint-disable-line no-unused-vars
    const updatedTemplates = {
      ...templates,
      [activeTab]: Object.keys(kycBoxes).length ? { ...rest, kyc_boxes: kycBoxes } : rest,
    };
    setSavingRegions(true);
    try {
      await saveTemplates(updatedTemplates);
      setTemplates(updatedTemplates);
      setRegionsModalOpen(false);
      toast('Photo & signature regions saved — new uploads will be cropped exactly there ✓', 'success');
    } catch (err) {
      toast(`Failed to save regions: ${err.message}`, 'error');
    } finally {
      setSavingRegions(false);
    }
  };

  const handleGenerateTemplate = async (e) => {
    e.preventDefault();
    if (!newTemplateName.trim()) {
      alert('Template Name is required');
      return;
    }
    if (!sampleFile) {
      alert('Please select a sample document file');
      return;
    }
    
    setGeneratingTemplate(true);
    try {
      // Build kyc_boxes from drawn regions (only non-null entries)
      let kycBoxesToSend = null;
      if (isKycTemplate && (createKycRegions.signature || createKycRegions.photo)) {
        kycBoxesToSend = {};
        if (createKycRegions.signature) kycBoxesToSend.signature = createKycRegions.signature;
        if (createKycRegions.photo) kycBoxesToSend.photo = createKycRegions.photo;
      }

      const res = await generateTemplateFromSample(newTemplateName, sampleFile, isKycTemplate, kycBoxesToSend, isVlmTemplate);
      toast(`Template "${res.template_name}" generated successfully ✓`, 'success');
      const updated = await getTemplates();
      setTemplates(updated || {});
      setActiveTab(res.template_name);
      setCreateTemplateModalOpen(false);
      setNewTemplateName('');
      setIsKycTemplate(false);
      setIsVlmTemplate(false);
      setSampleFile(null);
      setCreateKycRegions({ signature: null, photo: null });
    } catch (err) {
      toast(`Failed to generate template: ${err.message}`, 'error');
    } finally {
      setGeneratingTemplate(false);
    }
  };

  const handleSaveField = async (e) => {
    e.preventDefault();
    const key = formData.key.trim().toLowerCase().replace(/\s+/g, '_');
    
    if (!key) {
      alert('Field Key is required');
      return;
    }

    if (!formData.label.trim()) {
      alert('Field Label is required');
      return;
    }

    // Validate snake_case key pattern
    if (!/^[a-z0-9_]+$/.test(key)) {
      alert('Field Key must only contain lowercase letters, numbers, and underscores');
      return;
    }

    // Check uniqueness if adding new OR renaming
    const isNew = !editingField;
    const isRename = editingField && editingField.key !== key;
    if (isNew || isRename) {
      const exists = currentFields.some(f => f.key === key);
      if (exists) {
        alert(`A field with key "${key}" already exists in this template.`);
        return;
      }
    }

    const fieldObj = {
      key,
      label: formData.label.trim(),
      type: formData.type,
      required: formData.required,
      use_vlm: formData.use_vlm,
      description: formData.description.trim(),
      confidence_threshold: formData.confidence_threshold !== '' ? Number(formData.confidence_threshold) : null,
      weight: formData.weight !== '' && formData.weight !== null && formData.weight !== undefined ? Number(formData.weight) : 80
    };

    let updatedList;
    if (isNew) {
      updatedList = [...currentFields, fieldObj];
    } else {
      updatedList = currentFields.map(f => f.key === editingField.key ? fieldObj : f);
    }
    // Preserve template metadata (is_kyc flag) when updating fields
    const existingTemplate = templates[activeTab];
    const templateMeta = (existingTemplate && !Array.isArray(existingTemplate)) ? existingTemplate : {};
    const updatedTemplates = { ...templates, [activeTab]: { ...templateMeta, fields: updatedList } };

    try {
      setTemplates(updatedTemplates);
      await saveTemplates(updatedTemplates);
      setModalOpen(false);
      toast(`Field "${key}" ${isNew ? 'added' : 'updated'} successfully ✓`, 'success');
    } catch (err) {
      toast(`Failed to save field: ${err.message}`, 'error');
    }
  };

  if (loading) {
    return (
      <div className="page anim-slide-in" style={{ padding: '20px 0' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="skeleton" style={{ height: 40, width: '40%' }} />
          <div className="skeleton" style={{ height: 20, width: '60%' }} />
          <div className="skeleton" style={{ height: 260, width: '100%', marginTop: 20 }} />
        </div>
      </div>
    );
  }

  const templateKeys = Object.keys(templates);
  const openFolder = folderId ? batches.find((b) => b.id === folderId && b.templates) : null;

  return (
    <div className="page anim-slide-in">
      {/* ── Page Header ── */}
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', marginBottom: 20, flexWrap: 'wrap', gap: 12 }}>
        <div>
          <p style={{ fontSize: 13, color: 'var(--muted)', lineHeight: 1.7, maxWidth: 660, margin: 0 }}>
            Configure target fields for standard Document Processing workflows. Adding or editing fields here dictates which elements the underlying extraction agents look for.
          </p>
          
          {!openFolder && templateKeys.length > 0 && (
            <div style={{ display: 'flex', gap: 12, marginTop: 12, flexWrap: 'wrap' }}>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, color: 'var(--accent)', background: 'var(--accent-dim)', border: '1px solid rgba(79,110,247,0.2)', borderRadius: 99, padding: '3px 10px' }}>
                <FileCode size={10} /> {currentFields.length} Total Fields
              </span>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, color: 'var(--success)', background: 'var(--success-dim)', border: '1px solid var(--success-border)', borderRadius: 99, padding: '3px 10px' }}>
                <CheckCircle2 size={10} /> {requiredCount} Required Fields
              </span>
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 11, color: 'var(--text-dim)', background: 'var(--card-alt)', border: '1px solid var(--border)', borderRadius: 99, padding: '3px 10px' }}>
                {currentFields.length - requiredCount} Optional Fields
              </span>
            </div>
          )}
        </div>

        {/* Global actions */}
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => setBatchUploadOpen(true)}
            id="templates-generate-from-files-btn"
            title="Upload one or many files; related or unrelated content is sorted into templates"
          >
            <Files size={12} /> Generate from Files
          </button>
          {SHOW_SINGLE_SAMPLE_CREATE && (
            <button 
              className="btn btn-ghost btn-sm" 
              onClick={() => setCreateTemplateModalOpen(true)}
              id="templates-create-template-btn"
            >
              <Plus size={12} /> Create Template
            </button>
          )}
        </div>
      </div>

      <UploadFolders
        batches={batches}
        activeCount={templateKeys.length}
        selected={openFolder ? openFolder.id : null}
        onSelect={setFolderId}
        onReview={setReviewBatchId}
        onDelete={handleDeleteBatch}
      />

      {openFolder ? (
        <FolderView key={openFolder.id} batch={openFolder} onActivate={handleActivate} />
      ) : templateKeys.length === 0 ? (
        <div className="card" style={{ padding: '64px 24px', textAlign: 'center', marginTop: 20 }}>
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 14, maxWidth: 480, margin: '0 auto' }}>
            <div style={{
              background: 'rgba(79, 110, 247, 0.1)',
              color: 'var(--accent)',
              padding: 20,
              borderRadius: '50%',
              display: 'inline-flex',
              alignItems: 'center',
              justifyContent: 'center',
              marginBottom: 8
            }}>
              <FileCode size={40} />
            </div>
            <h3 style={{ fontSize: 18, fontWeight: 700, margin: 0, color: 'var(--text)' }}>No Templates Configured</h3>
            <p style={{ fontSize: 13, color: 'var(--muted)', lineHeight: 1.6, margin: 0 }}>
              You don't have any document templates set up yet. Use Generate from Files to upload one or more sample documents — a template is created for each kind of document found.
            </p>
            {SHOW_SINGLE_SAMPLE_CREATE && (
              <button 
                className="btn btn-ghost" 
                style={{ marginTop: 8 }}
                onClick={() => setCreateTemplateModalOpen(true)}
              >
                <Plus size={14} style={{ marginRight: 6 }} /> Create Template from Sample
              </button>
            )}
            <button
              className="btn btn-primary"
              style={{ marginTop: 8 }}
              onClick={() => setBatchUploadOpen(true)}
            >
              <Files size={14} style={{ marginRight: 6 }} /> Generate from Files
            </button>
          </div>
        </div>
      ) : (
        <>
          {/* ── Document Type Tabs ── */}
          <div className="tabs">
            {templateKeys.map((key) => {
            const tpl = templates[key];
            const kycFlag = tpl && !Array.isArray(tpl) && tpl.is_kyc;
            const vlmFlag = tpl && !Array.isArray(tpl) && tpl.use_vlm;
            return (
              <div 
                key={key}
                className={`tab ${activeTab === key ? 'active' : ''}`}
                onClick={() => { setActiveTab(key); setSearchQuery(''); }}
                style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}
              >
                {kycFlag && <ShieldCheck size={12} style={{ color: 'var(--accent)' }} />}
                {vlmFlag && <Eye size={12} style={{ color: 'var(--accent)' }} />}
                {key.split('_').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')}
                {kycFlag && (
                  <span style={{
                    fontSize: 9, fontWeight: 700, color: 'var(--accent)',
                    background: 'var(--accent-dim)', border: '1px solid rgba(79,110,247,0.25)',
                    padding: '1px 5px', borderRadius: 4, marginLeft: 2
                  }}>KYC</span>
                )}
                {vlmFlag && (
                  <span style={{
                    fontSize: 9, fontWeight: 700, color: 'var(--accent)',
                    background: 'var(--accent-dim)', border: '1px solid rgba(79,110,247,0.25)',
                    padding: '1px 5px', borderRadius: 4, marginLeft: 2
                  }}>VLM</span>
                )}
              </div>
            );
          })}
          </div>

          <TemplateSources template={templates[activeTab]} />

          {/* ── Search Bar & Filter Strip ── */}
          <div className="card" style={{ padding: '12px 16px', display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14, justifyContent: 'space-between', flexWrap: 'wrap' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexGrow: 1, minWidth: 240 }}>
              <Search size={14} style={{ color: 'var(--muted)' }} />
              <input 
                type="text" 
                placeholder="Filter fields by name, key, or description..."
                className="styled-input" 
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                style={{ border: 'none', background: 'transparent', padding: 0, fontSize: 13, width: '100%' }}
              />
              {searchQuery && (
                <button 
                  className="btn btn-ghost btn-sm" 
                  onClick={() => setSearchQuery('')}
                  style={{ padding: '2px 6px', border: 'none', background: 'transparent' }}
                >
                  <X size={12} />
                </button>
              )}
            </div>
            
            {/* Template specific actions aligned next to the search */}
            <div style={{ display: 'flex', gap: 8, flexShrink: 0 }}>
              {activeTab && (
                <label
                  title="Enable or disable VLM visual extraction for visual checkboxes / tick marks in this template"
                  style={{
                    display: 'inline-flex', alignItems: 'center', gap: 8,
                    cursor: 'pointer', fontSize: 12, fontWeight: 600,
                    color: isActiveVlm ? 'var(--accent)' : 'var(--muted)',
                    padding: '5px 12px',
                    borderRadius: 6,
                    background: isActiveVlm ? 'rgba(79, 110, 247, 0.08)' : 'var(--surface)',
                    border: isActiveVlm ? '1px solid rgba(79, 110, 247, 0.3)' : '1px solid var(--border)',
                    transition: 'all 0.2s ease',
                    userSelect: 'none',
                  }}
                >
                  <div
                    onClick={handleToggleTemplateVlm}
                    style={{
                      position: 'relative',
                      width: 34, height: 18,
                      borderRadius: 9,
                      background: isActiveVlm ? 'var(--accent)' : 'rgba(255,255,255,0.12)',
                      border: isActiveVlm ? 'none' : '1px solid var(--border)',
                      transition: 'background 0.2s ease',
                      cursor: 'pointer',
                      flexShrink: 0,
                    }}
                  >
                    <div style={{
                      position: 'absolute',
                      top: 2, left: isActiveVlm ? 17 : 2,
                      width: 14, height: 14,
                      borderRadius: '50%',
                      background: '#fff',
                      boxShadow: '0 1px 3px rgba(0,0,0,0.3)',
                      transition: 'left 0.2s ease',
                    }} />
                  </div>
                  Custom Extraction
                </label>
              )}
              {activeTab && isActiveKyc && (
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={handleOpenRegions}
                  title="Draw where the photo and signature sit on this document — they are cropped exactly there"
                  id="templates-kyc-regions-btn"
                >
                  <Crop size={12} /> Photo &amp; Signature Regions
                </button>
              )}
              {activeTab && (
                <button 
                  className="btn btn-danger btn-sm" 
                  onClick={handleDeleteTemplate}
                  title="Delete active template"
                  id="templates-delete-template-btn"
                >
                  <Trash2 size={12} /> Delete Template
                </button>
              )}
              {activeTab && (
                <button 
                  className="btn btn-primary btn-sm" 
                  onClick={handleOpenAddModal}
                  id="templates-add-field-btn"
                >
                  <Plus size={12} /> Add Field
                </button>
              )}
            </div>
          </div>

          {/* ── Fields Table Card ── */}
          <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
            <div className="table-wrap" style={{ maxHeight: 'calc(100vh - 280px)', overflowY: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                <thead>
                  <tr style={{ background: 'var(--card-alt)' }}>
                    <th style={{ padding: '12px 16px', width: '18%', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Field Name / Key</th>
                    <th style={{ padding: '12px 16px', width: '10%', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Type</th>
                    <th style={{ padding: '12px 16px', width: '28%', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Description</th>
                    <th style={{ padding: '12px 16px', width: '12%', textAlign: 'center', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Highlight Threshold</th>
                    <th style={{ padding: '12px 16px', width: '10%', textAlign: 'center', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Weight</th>
                    <th style={{ padding: '12px 16px', width: '8%', textAlign: 'center', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Required</th>
                    <th style={{ padding: '12px 16px', width: '8%', textAlign: 'right', position: 'sticky', top: 0, zIndex: 10, background: 'var(--card-alt)' }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredFields.length === 0 ? (
                    <tr>
                      <td colSpan={7} style={{ padding: '40px 16px', textAlign: 'center', color: 'var(--muted)' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
                          <AlertCircle size={24} style={{ opacity: 0.5 }} />
                          <span>No fields match the search query</span>
                        </div>
                      </td>
                    </tr>
                  ) : (
                    filteredFields.map((field, idx) => {
                      const TypeIcon = TYPE_ICONS[field.type] || Type;
                      return (
                        <tr key={field.key} style={{ cursor: 'default' }}>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top' }}>
                            <div style={{ fontWeight: 600, fontSize: 13, color: 'var(--text)', display: 'flex', alignItems: 'center', gap: 6 }}>
                              {field.label}
                              {field.use_vlm && (
                                <span style={{
                                  fontSize: 9, fontWeight: 700, color: 'var(--accent)',
                                  background: 'var(--accent-dim)', border: '1px solid rgba(79,110,247,0.25)',
                                  padding: '1px 5px', borderRadius: 4, display: 'inline-flex', alignItems: 'center', gap: 3
                                }} title="Visual checkbox/mark verified via VLM"><Eye size={9} /> VLM</span>
                              )}
                            </div>
                            <code style={{ fontSize: 11, color: 'var(--muted)', background: 'var(--surface-sunken)', padding: '2px 5px', borderRadius: 4, marginTop: 4, display: 'inline-block', fontFamily: 'monospace' }}>
                              {field.key}
                            </code>
                          </td>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top' }}>
                            <span style={{ 
                              display: 'inline-flex', 
                              alignItems: 'center', 
                              gap: 6, 
                              fontSize: 11, 
                              fontWeight: 500,
                              color: 'var(--text-dim)',
                              background: 'var(--card-alt)',
                              border: '1px solid var(--border)',
                              padding: '3px 8px',
                              borderRadius: 6
                            }}>
                              <TypeIcon size={11} style={{ color: 'var(--accent)' }} />
                              {field.type}
                            </span>
                          </td>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top', color: 'var(--text-dim)', fontSize: 12, lineHeight: 1.5, whiteSpace: 'normal', maxBreakWord: 'break-all' }}>
                            {field.description || <span style={{ fontStyle: 'italic', color: 'var(--muted)' }}>No description provided.</span>}
                          </td>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top', textAlign: 'center' }}>
                            {field.confidence_threshold !== undefined && field.confidence_threshold !== null ? (
                              <span style={{ fontWeight: 600, color: 'var(--warn)' }}>{field.confidence_threshold}%</span>
                            ) : (
                              <span style={{ color: 'var(--muted)', fontSize: 11 }}>{fieldHighlightThreshold}% (Default)</span>
                            )}
                          </td>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top', textAlign: 'center' }}>
                            <span style={{
                              display: 'inline-flex', alignItems: 'center', gap: 4,
                              fontSize: 11, fontWeight: 600,
                              color: (field.weight ?? 80) >= 70 ? 'var(--accent)' : (field.weight ?? 80) >= 40 ? 'var(--warn)' : 'var(--muted)',
                              background: (field.weight ?? 80) >= 70 ? 'var(--accent-dim)' : (field.weight ?? 80) >= 40 ? 'rgba(245,158,11,0.1)' : 'var(--surface-sunken)',
                              border: `1px solid ${(field.weight ?? 80) >= 70 ? 'rgba(79,110,247,0.2)' : (field.weight ?? 80) >= 40 ? 'rgba(245,158,11,0.2)' : 'var(--border)'}`,
                              padding: '2px 8px', borderRadius: 99,
                            }}>{field.weight ?? 80}%</span>
                          </td>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top', textAlign: 'center' }}>
                            {field.required ? (
                              <span className="badge badge-green" style={{ fontSize: 9 }}>Yes</span>
                            ) : (
                              <span className="badge badge-gray" style={{ fontSize: 9, opacity: 0.6 }}>No</span>
                            )}
                          </td>
                          <td style={{ padding: '12px 16px', verticalAlign: 'top', textAlign: 'right' }}>
                            <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
                              <button 
                                className="btn btn-ghost btn-sm" 
                                style={{ padding: 4 }}
                                onClick={() => handleOpenEditModal(field)}
                                title="Edit Field"
                              >
                                <Edit2 size={11} />
                              </button>
                              <button 
                                className="btn btn-danger btn-sm" 
                                style={{ padding: 4 }}
                                onClick={() => handleDeleteField(field.key)}
                                title="Delete Field"
                              >
                                <Trash2 size={11} />
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>


        </>
      )}

      {/* ── Edit/Add Field Modal ── */}
      {modalOpen && (
        <Modal
          title={editingField ? 'Edit Extraction Field' : 'Add Extraction Field'}
          subtitle={editingField ? `Modify parameters for ${editingField.key}` : 'Configure a new target field for this document schema'}
          onClose={() => setModalOpen(false)}
          footer={
            <div style={{ display: 'flex', gap: 8, width: '100%', justifyContent: 'flex-end' }}>
              <button 
                type="button" 
                className="btn btn-ghost btn-sm"
                onClick={() => setModalOpen(false)}
              >
                Cancel
              </button>
              <button 
                type="submit" 
                form="field-form"
                className="btn btn-primary btn-sm"
              >
                Save Field
              </button>
            </div>
          }
        >
          <form id="field-form" onSubmit={handleSaveField} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            {/* Field Key */}
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Field Key (Database Identifier) <span style={{ color: 'var(--danger)' }}>*</span>
              </label>
              <input
                type="text"
                className="styled-input"
                value={formData.key}
                disabled={!!editingField} // Disable renaming database key once created to preserve system map references
                placeholder="e.g. tax_registration_number"
                onChange={(e) => setFormData(prev => ({ ...prev, key: e.target.value }))}
                required
              />
              <span style={{ fontSize: 10, color: 'var(--muted)', marginTop: 4, display: 'block' }}>
                Must be snake_case (lowercase letters, numbers, underscores only). {editingField && 'Key cannot be renamed.'}
              </span>
            </div>

            {/* Field Label */}
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Display Label <span style={{ color: 'var(--danger)' }}>*</span>
              </label>
              <input
                type="text"
                className="styled-input"
                value={formData.label}
                placeholder="e.g. Tax Registration Number"
                onChange={(e) => setFormData(prev => ({ ...prev, label: e.target.value }))}
                required
              />
            </div>

            {/* Data Type */}
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Data Type <span style={{ color: 'var(--danger)' }}>*</span>
              </label>
              <select
                className="styled-select"
                value={formData.type}
                onChange={(e) => setFormData(prev => ({ ...prev, type: e.target.value }))}
              >
                <option value="Text">Text</option>
                <option value="Number">Number</option>
                <option value="Date">Date</option>
                <option value="Boolean">Boolean</option>
                <option value="Array of Text">Array of Text</option>
                <option value="Array of Objects">Array of Objects</option>
              </select>
            </div>

            {/* Description */}
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Description / Context Hint
              </label>
              <textarea
                className="styled-input"
                value={formData.description}
                placeholder="Explain what the extractor agent should look for..."
                onChange={(e) => setFormData(prev => ({ ...prev, description: e.target.value }))}
                style={{ minHeight: 60, resize: 'vertical' }}
              />
            </div>

            {/* Custom Confidence Threshold */}
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Custom Highlight Threshold (%)
              </label>
              <input
                type="number"
                min="0"
                max="100"
                className="styled-input"
                value={formData.confidence_threshold}
                placeholder={`Leave blank to use default (${fieldHighlightThreshold}%)`}
                onChange={(e) => setFormData(prev => ({ ...prev, confidence_threshold: e.target.value }))}
              />
              <span style={{ fontSize: 10, color: 'var(--muted)', marginTop: 4, display: 'block' }}>
                Highlight this field if its extraction confidence falls below this value.
              </span>
            </div>

            {/* Field Weight (for document confidence calculation) */}
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Field Weight (%) — Document Confidence
              </label>
              <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                <input
                  type="range"
                  min="0"
                  max="100"
                  value={formData.weight}
                  onChange={(e) => setFormData(prev => ({ ...prev, weight: Number(e.target.value) }))}
                  style={{ flex: 1, accentColor: 'var(--accent)', cursor: 'pointer' }}
                />
                <input
                  type="number"
                  min="0"
                  max="100"
                  className="styled-input"
                  value={formData.weight}
                  onChange={(e) => setFormData(prev => ({ ...prev, weight: e.target.value === '' ? '' : Number(e.target.value) }))}
                  style={{ width: 64, textAlign: 'center', padding: '4px 6px', fontSize: 13, fontWeight: 600 }}
                />
              </div>
              <span style={{ fontSize: 10, color: 'var(--muted)', marginTop: 4, display: 'block' }}>
                How much this field contributes to the overall document confidence score. Higher = more impact. Default is 80%.
              </span>
            </div>

            {/* Required Toggle */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '4px 0' }}>
              <input
                type="checkbox"
                id="required-checkbox"
                checked={formData.required}
                onChange={(e) => setFormData(prev => ({ ...prev, required: e.target.checked }))}
                style={{ width: 14, height: 14, accentColor: 'var(--accent)', cursor: 'pointer' }}
              />
              <label htmlFor="required-checkbox" style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', cursor: 'pointer' }}>
                Required Field (validations fail if missing)
              </label>
            </div>

            {/* VLM Field Toggle */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '4px 0' }}>
              <input
                type="checkbox"
                id="use-vlm-field-checkbox"
                checked={formData.use_vlm}
                onChange={(e) => setFormData(prev => ({ ...prev, use_vlm: e.target.checked }))}
                style={{ width: 14, height: 14, accentColor: 'var(--accent)', cursor: 'pointer' }}
              />
              <label htmlFor="use-vlm-field-checkbox" style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <Eye size={12} style={{ color: 'var(--accent)' }} />
                Use VLM Visual Inspection (for checkboxes, tick marks, or visual shapes)
              </label>
            </div>
          </form>
        </Modal>
      )}

      {/* ── Create Template Modal ── */}
      {batchUploadOpen && (
        <BatchUploadModal
          toast={toast}
          onClose={() => setBatchUploadOpen(false)}
          onCreated={handleBatchCreated}
        />
      )}

      {reviewBatchId && (
        <BatchReviewModal
          batchId={reviewBatchId}
          templates={templates}
          toast={toast}
          onClose={() => setReviewBatchId(null)}
          onApplied={handleBatchApplied}
        />
      )}

      {createTemplateModalOpen && (
        <Modal
          title="Create Template from Sample Document"
          subtitle="Upload a sample document and the AI will analyze its layout and fields to generate a template."
          onClose={() => !generatingTemplate && setCreateTemplateModalOpen(false)}
          wide={isKycTemplate && !!samplePreviewUrl}
          footer={
            <div style={{ display: 'flex', gap: 8, width: '100%', justifyContent: 'flex-end' }}>
              <button 
                type="button" 
                className="btn btn-ghost btn-sm"
                onClick={() => setCreateTemplateModalOpen(false)}
                disabled={generatingTemplate}
              >
                Cancel
              </button>
              <button 
                type="submit" 
                form="generate-template-form"
                className="btn btn-primary btn-sm"
                disabled={generatingTemplate}
              >
                {generatingTemplate ? (
                  <>
                    <span className="spinner" style={{ marginRight: 6 }} />
                    Generating Schema...
                  </>
                ) : 'Generate Template'}
              </button>
            </div>
          }
        >
          <form id="generate-template-form" onSubmit={handleGenerateTemplate} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Template / Document Type Name <span style={{ color: 'var(--danger)' }}>*</span>
              </label>
              <input
                type="text"
                className="styled-input"
                value={newTemplateName}
                placeholder="e.g. Purchase Order, Utility Bill, Invoice"
                onChange={(e) => setNewTemplateName(e.target.value)}
                required
                disabled={generatingTemplate}
              />
              <span style={{ fontSize: 10, color: 'var(--muted)', marginTop: 4, display: 'block' }}>
                This name will be used to identify and classify documents of this type.
              </span>
            </div>

            {/* KYC Document Toggle */}
            <div style={{
              display: 'flex', alignItems: 'center', gap: 10, padding: '10px 14px',
              background: isKycTemplate ? 'rgba(79, 110, 247, 0.08)' : 'var(--surface-sunken)',
              border: isKycTemplate ? '1.5px solid rgba(79, 110, 247, 0.3)' : '1px solid var(--border)',
              borderRadius: 'var(--radius)', cursor: 'pointer',
              transition: 'all 0.2s ease'
            }} onClick={() => !generatingTemplate && setIsKycTemplate(prev => !prev)}>
              <input
                type="checkbox"
                id="kyc-toggle"
                checked={isKycTemplate}
                onChange={(e) => setIsKycTemplate(e.target.checked)}
                disabled={generatingTemplate}
                style={{ width: 16, height: 16, accentColor: 'var(--accent)', cursor: 'pointer' }}
              />
              <div style={{ flex: 1 }}>
                <label htmlFor="kyc-toggle" style={{ fontSize: 13, fontWeight: 600, color: 'var(--text)', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6 }}>
                  <ShieldCheck size={14} style={{ color: 'var(--accent)' }} />
                  KYC Identity Document
                </label>
                <span style={{ fontSize: 11, color: 'var(--muted)', marginTop: 2, display: 'block' }}>
                  Enable signature and photo extraction from identity cards (Aadhaar, PAN, etc.)
                </span>
              </div>
            </div>

            {/* VLM Field Extraction Toggle */}
            <div style={{
              display: 'flex', alignItems: 'center', gap: 10, padding: '10px 14px',
              background: isVlmTemplate ? 'rgba(79, 110, 247, 0.08)' : 'var(--surface-sunken)',
              border: isVlmTemplate ? '1.5px solid rgba(79, 110, 247, 0.3)' : '1px solid var(--border)',
              borderRadius: 'var(--radius)', cursor: 'pointer',
              transition: 'all 0.2s ease'
            }} onClick={() => !generatingTemplate && setIsVlmTemplate(prev => !prev)}>
              <input
                type="checkbox"
                id="vlm-toggle"
                checked={isVlmTemplate}
                onChange={(e) => setIsVlmTemplate(e.target.checked)}
                disabled={generatingTemplate}
                style={{ width: 16, height: 16, accentColor: 'var(--accent)', cursor: 'pointer' }}
              />
              <div style={{ flex: 1 }}>
                <label htmlFor="vlm-toggle" style={{ fontSize: 13, fontWeight: 600, color: 'var(--text)', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6 }}>
                  <Eye size={14} style={{ color: 'var(--accent)' }} />
                  Enable VLM Visual Field Extraction
                </label>
                <span style={{ fontSize: 11, color: 'var(--muted)', marginTop: 2, display: 'block' }}>
                  Enable Mistral VLM visual reasoning for checkboxes, tick marks (✓), and visual selections
                </span>
              </div>
            </div>

            <div>
              <label style={{ display: 'block', fontSize: 12, fontWeight: 600, color: 'var(--text-dim)', marginBottom: 6 }}>
                Upload Sample Document <span style={{ color: 'var(--danger)' }}>*</span>
              </label>
              <div 
                style={{
                  border: '1.5px dashed var(--border)',
                  borderRadius: 'var(--radius)',
                  padding: '24px 16px',
                  textAlign: 'center',
                  background: 'var(--surface-sunken)',
                  cursor: 'pointer',
                  position: 'relative'
                }}
                onClick={() => !generatingTemplate && document.getElementById('sample-file-input').click()}
              >
                <input
                  id="sample-file-input"
                  type="file"
                  accept=".pdf,.docx,.png,.jpg,.jpeg,.webp"
                  onChange={(e) => {
                    if (e.target.files.length) {
                      setSampleFile(e.target.files[0]);
                    }
                  }}
                  style={{ display: 'none' }}
                  disabled={generatingTemplate}
                />
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
                  <span style={{ color: 'var(--accent)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>
                    <Plus size={24} />
                  </span>
                  <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--text)' }}>
                    {sampleFile ? sampleFile.name : 'Select sample file...'}
                  </span>
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                    {sampleFile ? `${(sampleFile.size / 1024).toFixed(0)} KB` : 'Accepts PDF, DOCX, PNG, JPG up to 10MB'}
                  </span>
                </div>
              </div>
            </div>

            {/* Visual Region Selector — shown when KYC + image file */}
            {isKycTemplate && samplePreviewUrl && (
              <div style={{
                padding: 16, borderRadius: 'var(--radius)',
                background: 'rgba(79, 110, 247, 0.04)',
                border: '1px solid rgba(79, 110, 247, 0.15)',
              }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 10 }}>
                  <Crop size={14} style={{ color: 'var(--accent)' }} />
                  <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--text)' }}>Select Extraction Regions</span>
                  <span style={{
                    fontSize: 9, fontWeight: 700, color: 'var(--accent)',
                    background: 'var(--accent-dim)', border: '1px solid rgba(79,110,247,0.25)',
                    padding: '1px 5px', borderRadius: 4,
                  }}>Optional</span>
                </div>
                <p style={{ fontSize: 11, color: 'var(--muted)', margin: '0 0 10px 0', lineHeight: 1.5 }}>
                  Draw rectangles on the sample image to define where the signature and photo are located. These coordinates will be used for precise extraction.
                </p>
                <RegionSelector
                  imageUrl={samplePreviewUrl}
                  regions={createKycRegions}
                  onChange={setCreateKycRegions}
                />
              </div>
            )}

            {/* PDF notice */}
            {isKycTemplate && sampleFile && !samplePreviewUrl && (
              <div style={{
                padding: '10px 14px', borderRadius: 'var(--radius)',
                background: 'rgba(245, 158, 11, 0.08)',
                border: '1px solid rgba(245, 158, 11, 0.2)',
                fontSize: 11, color: 'var(--warn)', lineHeight: 1.5,
              }}>
                <strong>Note:</strong> Visual region selection is available for image files (PNG, JPG, WEBP). For a PDF, create the template, then use <strong>Photo &amp; Signature Regions</strong> on it with an image (PNG/JPG) of the same form.
              </div>
            )}
          </form>
        </Modal>
      )}

      {/* ── Photo & Signature Regions Modal ── */}
      {regionsModalOpen && (
        <Modal
          title="Photo & Signature Regions"
          subtitle="Uploaded documents of this type are cropped exactly at these regions."
          onClose={() => !savingRegions && setRegionsModalOpen(false)}
          wide={!!regionsPreviewUrl}
          footer={
            <div style={{ display: 'flex', gap: 8, width: '100%', justifyContent: 'flex-end' }}>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setRegionsModalOpen(false)} disabled={savingRegions}>
                Cancel
              </button>
              <button type="button" className="btn btn-primary btn-sm" onClick={handleSaveRegions} disabled={savingRegions}>
                {savingRegions ? <><span className="spinner" style={{ marginRight: 6 }} />Saving...</> : 'Save Regions'}
              </button>
            </div>
          }
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ fontSize: 12, color: 'var(--text-dim)', lineHeight: 1.5 }}>
              Select an image (PNG, JPG or WEBP) of this document — the same layout your customers fill in —
              then draw a box around the <strong>photo</strong> and around the <strong>signature</strong>.
              Leave a little margin around the signature so long pen strokes are not clipped.
            </div>
            <input
              type="file"
              accept=".png,.jpg,.jpeg,.webp"
              disabled={savingRegions}
              onChange={(e) => e.target.files.length && setRegionsSample(e.target.files[0])}
            />
            {regionsPreviewUrl ? (
              <RegionSelector imageUrl={regionsPreviewUrl} regions={regionsDraft} onChange={setRegionsDraft} />
            ) : (
              <div style={{ fontSize: 11, color: 'var(--muted)' }}>
                {regionsDraft.signature || regionsDraft.photo
                  ? `Saved now: ${[regionsDraft.photo && 'photo', regionsDraft.signature && 'signature'].filter(Boolean).join(' and ')}. Select an image to view or redraw them.`
                  : 'No regions saved yet — photo and signature are located automatically until you draw them.'}
              </div>
            )}
          </div>
        </Modal>
      )}
    </div>
  );
}

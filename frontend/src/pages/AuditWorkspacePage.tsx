import { useCallback, useEffect, useState } from 'react';
import FlowGraphCanvas from '../components/FlowGraphCanvas';
import LegalInspectorPanel, { type InspectorTab } from '../components/LegalInspectorPanel';
import { useAudit } from '../hooks/useAudit';
import type { AuditEnvelope, EvidenceRef } from '../types/forensics';
import { AuditError, AuditProcessing, Breadcrumbs, WorkbenchSkeleton, pickInitialFrame } from './WorkbenchChrome';

function Workspace({ envelope }: { envelope: AuditEnvelope }) {
  const { report } = envelope;
  const [selectedFrameId, setSelectedFrameId] = useState(() => pickInitialFrame(envelope));
  const [activeTab, setActiveTab] = useState<InspectorTab>('violations');
  const [focusBoxId, setFocusBoxId] = useState<string | null>(null);

  useEffect(() => {
    setSelectedFrameId(pickInitialFrame(envelope));
    setActiveTab('violations');
    setFocusBoxId(null);
  }, [envelope]);

  const selectFromGraph = useCallback((frameId: string) => {
    setSelectedFrameId(frameId);
    setFocusBoxId(null);
    setActiveTab('evidence');
  }, []);

  const focusEvidence = useCallback((ref: EvidenceRef) => {
    setSelectedFrameId(ref.frame_id);
    setFocusBoxId(ref.box_id);
    setActiveTab('evidence');
  }, []);

  return (
    <>
      <Breadcrumbs envelope={envelope} view="audit" />
      <main className="mx-auto max-w-[1600px] px-4 py-5 sm:px-6">
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <FlowGraphCanvas report={report} selectedFrameId={selectedFrameId} onSelectFrame={selectFromGraph} />
          <LegalInspectorPanel
            report={report}
            selectedFrameId={selectedFrameId}
            onSelectFrame={(id) => {
              setSelectedFrameId(id);
              setFocusBoxId(null);
            }}
            activeTab={activeTab}
            onTabChange={setActiveTab}
            focusBoxId={focusBoxId}
            onFocusEvidence={focusEvidence}
          />
        </div>
      </main>
    </>
  );
}

export default function AuditWorkspacePage({ auditId }: { auditId: string }) {
  const { state, reload } = useAudit(auditId);
  if (state.status === 'loading') return <WorkbenchSkeleton />;
  if (state.status === 'processing') return <AuditProcessing auditId={state.auditId} onRetry={reload} />;
  if (state.status === 'error') return <AuditError state={state} auditId={auditId} onRetry={reload} />;
  return <Workspace envelope={state.envelope} />;
}

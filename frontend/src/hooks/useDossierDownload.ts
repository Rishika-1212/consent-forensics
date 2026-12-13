import { useCallback, useRef, useState } from 'react';
import { describeError, downloadDossierPdf } from '../api/client';
import { useToast } from '../components/Toaster';
import { saveBlob } from '../lib/browser';
import type { AuditReport } from '../types/forensics';

/**
 * Downloads the server-sealed NCH dossier PDF from GET /api/v1/audits/{audit_id}/dossier.pdf.
 */
export function useDossierDownload(report: AuditReport): { download: () => Promise<void>; busy: boolean } {
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  const inFlight = useRef(false);

  const download = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    const filename = `ccpa-dossier-${report.audit_id}.pdf`;
    try {
      const blob = await downloadDossierPdf(report.audit_id);
      saveBlob(blob, filename);
      toast.success({
        title: 'Dossier downloaded',
        description: `${filename} · sealed with SHA-256 evidence digest.`,
      });
    } catch (error) {
      toast.error({
        title: 'Dossier download failed',
        description: describeError(error),
        action: { label: 'Try again', onClick: () => void download() },
      });
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }, [report.audit_id, toast]);

  return { download, busy };
}

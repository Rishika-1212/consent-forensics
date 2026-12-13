/**
 * Self-contained browser A4 PDF generator for offline/fallback NCH Complaint Dossiers.
 * Produces valid %PDF-1.4 binary bytes (with embedded JPEG /DCTDecode evidence frames)
 * without requiring server connectivity or external npm PDF dependencies.
 */
import { getClause, NCH_CHANNELS } from '../constants/ccpaClauses';
import type { AuditReport } from '../types/forensics';

const A4_W = 595.28;
const A4_H = 841.89;
const MARGIN = 44;

function toAscii(text: string): string {
  return text
    .replace(/₹/g, 'INR ')
    .replace(/[–—]/g, '-')
    .replace(/[“”]/g, '"')
    .replace(/[‘’]/g, "'")
    .replace(/[^\x20-\x7E]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function pdfEscape(text: string): string {
  return text.replace(/\\/g, '\\\\').replace(/\(/g, '\\(').replace(/\)/g, '\\)');
}

function wrapText(text: string, maxChars: number): string[] {
  const words = toAscii(text).split(' ');
  const lines: string[] = [];
  let current = '';
  for (const word of words) {
    if (!word) continue;
    if (!current) {
      current = word;
    } else if (current.length + 1 + word.length <= maxChars) {
      current += ` ${word}`;
    } else {
      lines.push(current);
      current = word;
    }
  }
  if (current) lines.push(current);
  return lines.length > 0 ? lines : [''];
}

function dataUrlToJpegBytes(dataUrl: string | null | undefined): Uint8Array | null {
  if (!dataUrl || !dataUrl.startsWith('data:image/jpeg;base64,')) return null;
  try {
    const b64 = dataUrl.slice('data:image/jpeg;base64,'.length);
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  } catch {
    return null;
  }
}

export async function generateLocalDossierPdf(report: AuditReport): Promise<Blob> {
  const objects: (string | Uint8Array)[] = [];
  const addObj = (body: string | Uint8Array): number => {
    objects.push(body);
    return objects.length; // 1-based object id
  };

  const fontRegular = addObj('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>');
  const fontBold = addObj('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>');
  const fontMono = addObj('<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>');

  const pageIds: number[] = [];
  const pagesObjId = addObj(''); // placeholder updated at end

  const buildPage = (streamContent: string, xObjects: Record<string, number> = {}) => {
    const xObjEntries = Object.entries(xObjects)
      .map(([name, id]) => `/${name} ${id} 0 R`)
      .join(' ');
    const xObjDict = xObjEntries ? `/XObject << ${xObjEntries} >>` : '';
    const contentId = addObj(`<< /Length ${streamContent.length} >>\nstream\n${streamContent}\nendstream`);
    const pageId = addObj(
      `<< /Type /Page /Parent ${pagesObjId} 0 R /MediaBox [0 0 ${A4_W} ${A4_H}] /Resources << /Font << /F1 ${fontRegular} 0 R /F2 ${fontBold} 0 R /F3 ${fontMono} 0 R >> ${xObjDict} >> /Contents ${contentId} 0 R >>`,
    );
    pageIds.push(pageId);
  };

  // --- Page 1: Forensic Findings & Custody Summary ---
  const ops: string[] = [];
  let y = A4_H - MARGIN;
  const drawLine = (font: 'F1' | 'F2' | 'F3', size: number, text: string, x = MARGIN, lead = 14, colorRgb = '0.06 0.09 0.16') => {
    ops.push(`BT /${font} ${size} Tf ${colorRgb} rg 1 0 0 1 ${x.toFixed(1)} ${y.toFixed(1)} Tm (${pdfEscape(toAscii(text))}) Tj ET`);
    y -= lead;
  };

  // Dark header bar
  ops.push(`0.06 0.09 0.16 rg 0 ${(A4_H - 64).toFixed(1)} ${A4_W} 64 re f`);
  ops.push(`BT /F2 16 Tf 1 1 1 rg 1 0 0 1 ${MARGIN} ${(A4_H - 36).toFixed(1)} Tm (${pdfEscape('CONSENT-FORENSICS // NCH COMPLAINT DOSSIER')}) Tj ET`);
  ops.push(`BT /F1 9 Tf 0.8 0.85 0.9 rg 1 0 0 1 ${MARGIN} ${(A4_H - 52).toFixed(1)} Tm (${pdfEscape(`CCPA Dark Patterns Guidelines, 2023 & DPDP Act, 2023 Sec 6(4) | NCH Toll-Free ${NCH_CHANNELS.tollFree}`)}) Tj ET`);
  y = A4_H - 86;

  drawLine('F2', 12, `Session: ${report.title}`, MARGIN, 16);
  drawLine('F3', 9, `Audit ID: ${report.audit_id}   Captured: ${report.created_at}`, MARGIN, 14, '0.3 0.35 0.42');
  drawLine('F3', 9, `Evidence Digest (SHA-256): ${report.dossier_digest_sha256}`, MARGIN, 18, '0 0.45 0.45');

  drawLine('F2', 11, '1. Choice Asymmetry & Price-Drift Metrics', MARGIN, 16);
  drawLine(
    'F1',
    10,
    `Choice Asymmetry Index (CAI): ${report.choice_asymmetry.score.toFixed(1)} / 10 (${report.choice_asymmetry.friction_level})   |   Accept Clicks: ${report.choice_asymmetry.accept_clicks} vs Decline Clicks: ${report.choice_asymmetry.decline_clicks}`,
    MARGIN,
    14,
  );
  drawLine(
    'F1',
    10,
    `Price Drift: Initial INR ${report.price_drift.base_inr.toFixed(2)} -> Final INR ${report.price_drift.final_inr.toFixed(2)} (Delta: +INR ${report.price_drift.delta_inr.toFixed(2)})`,
    MARGIN,
    18,
  );

  drawLine('F2', 11, `2. Statutory Findings (${report.violations.length})`, MARGIN, 16);
  if (report.violations.length === 0) {
    drawLine('F1', 10, 'No CCPA Annexure 1 dark patterns or DPDP Sec 6(4) withdrawal asymmetries detected.', MARGIN + 8, 16);
  } else {
    for (const [idx, v] of report.violations.slice(0, 5).entries()) {
      if (y < 200) break;
      const clause = getClause(v.clause_id);
      drawLine('F2', 10, `${idx + 1}. [${clause.shortCitation}] ${v.title} (Severity: ${v.severity.toUpperCase()})`, MARGIN + 4, 13, '0.75 0.08 0.16');
      for (const ln of wrapText(v.summary, 88).slice(0, 3)) {
        drawLine('F1', 9.5, ln, MARGIN + 12, 12);
      }
      y -= 4;
    }
  }

  y -= 6;
  drawLine('F2', 11, '3. Chain of Custody (SHA-256 Screen Digests)', MARGIN, 16);
  for (const rec of report.chain_of_custody.slice(0, 6)) {
    if (y < 90) break;
    drawLine('F3', 8.5, `#${report.frames.find((f) => f.frame_id === rec.frame_id)?.index ?? '-'} ${rec.filename.slice(0, 26).padEnd(26, ' ')}  SHA256: ${rec.sha256}`, MARGIN + 4, 12);
  }

  y = Math.min(y - 10, 88);
  drawLine('F1', 9, `Filing Guidance: Call NCH Toll-Free ${NCH_CHANNELS.tollFree} or file online at ${NCH_CHANNELS.portal} with this PDF attached.`, MARGIN, 13, '0.2 0.25 0.32');
  buildPage(ops.join('\n'));

  // --- Subsequent Pages: Embedded Evidence Frames (up to 2 frames per page) ---
  for (let i = 0; i < report.frames.length; i += 2) {
    const chunk = report.frames.slice(i, i + 2);
    const frameOps: string[] = [];
    const xObjs: Record<string, number> = {};
    let fy = A4_H - MARGIN;
    frameOps.push(`BT /F2 12 Tf 0.06 0.09 0.16 rg 1 0 0 1 ${MARGIN} ${fy.toFixed(1)} Tm (${pdfEscape(`Evidence Frames ${i + 1}-${i + chunk.length} (${report.audit_id})`)}) Tj ET`);
    fy -= 24;

    for (let j = 0; j < chunk.length; j++) {
      const f = chunk[j];
      frameOps.push(`BT /F2 10 Tf 0.06 0.09 0.16 rg 1 0 0 1 ${MARGIN} ${fy.toFixed(1)} Tm (${pdfEscape(toAscii(`Screen ${f.index}: ${f.step_label} (${f.source_filename})`))}) Tj ET`);
      fy -= 13;
      frameOps.push(`BT /F3 8 Tf 0.35 0.4 0.48 rg 1 0 0 1 ${MARGIN} ${fy.toFixed(1)} Tm (${pdfEscape(`SHA-256: ${f.sha256}`)}) Tj ET`);
      fy -= 10;

      const jpeg = dataUrlToJpegBytes(f.image_url);
      const boxH = 310;
      const boxW = A4_W - MARGIN * 2;
      if (jpeg) {
        const aspect = (f.width || 600) / Math.max(1, f.height || 900);
        let drawH = boxH;
        let drawW = drawH * aspect;
        if (drawW > boxW) {
          drawW = boxW;
          drawH = drawW / aspect;
        }
        const imgHeader = `<< /Type /XObject /Subtype /Image /Width ${Math.max(1, f.width)} /Height ${Math.max(1, f.height)} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${jpeg.length} >>\nstream\n`;
        const enc = new TextEncoder();
        const head = enc.encode(imgHeader);
        const tail = enc.encode('\nendstream');
        const full = new Uint8Array(head.length + jpeg.length + tail.length);
        full.set(head, 0);
        full.set(jpeg, head.length);
        full.set(tail, head.length + jpeg.length);
        const imgObjId = addObj(full);
        const name = `Im${j}`;
        xObjs[name] = imgObjId;
        frameOps.push(`q ${drawW.toFixed(1)} 0 0 ${drawH.toFixed(1)} ${MARGIN.toFixed(1)} ${(fy - drawH).toFixed(1)} cm /${name} Do Q`);
      }
      fy -= boxH + 22;
    }
    buildPage(frameOps.join('\n'), xObjs);
  }

  objects[pagesObjId - 1] = `<< /Type /Pages /Count ${pageIds.length} /Kids [${pageIds.map((id) => `${id} 0 R`).join(' ')}] >>`;
  const catalogId = addObj(`<< /Type /Catalog /Pages ${pagesObjId} 0 R >>`);

  // Assemble binary PDF with exact xref offsets
  const encoder = new TextEncoder();
  const chunks: Uint8Array[] = [];
  let offset = 0;
  const pushBytes = (bytes: Uint8Array) => {
    chunks.push(bytes);
    offset += bytes.length;
  };
  const pushStr = (s: string) => pushBytes(encoder.encode(s));

  pushStr('%PDF-1.4\n%\xFF\xFF\xFF\xFF\n');
  const offsets: number[] = [];
  for (let i = 0; i < objects.length; i++) {
    offsets.push(offset);
    pushStr(`${i + 1} 0 obj\n`);
    const body = objects[i];
    if (typeof body === 'string') pushStr(body);
    else pushBytes(body);
    pushStr('\nendobj\n');
  }
  const xrefOffset = offset;
  pushStr(`xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`);
  for (const off of offsets) {
    pushStr(`${String(off).padStart(10, '0')} 00000 n \n`);
  }
  pushStr(`trailer\n<< /Size ${objects.length + 1} /Root ${catalogId} 0 R >>\nstartxref\n${xrefOffset}\n%%EOF\n`);

  const merged = new Uint8Array(offset);
  let pos = 0;
  for (const c of chunks) {
    merged.set(c, pos);
    pos += c.length;
  }
  return new Blob([merged], { type: 'application/pdf' });
}

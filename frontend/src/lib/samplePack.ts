/**
 * Builds the "sample checkout pack" from the real PNG frames of the seeded
 * reference case studies stored on the backend / Supabase Storage.
 */
import { getAuditReport, getPresets } from '../api/client';
import { createZip, type ZipEntry } from './zip';

async function fetchFramePng(url: string): Promise<Uint8Array<ArrayBuffer>> {
  const res = await fetch(url, { mode: 'cors' });
  if (!res.ok) throw new Error(`Failed to fetch sample frame (${res.status})`);
  const buf = await res.arrayBuffer();
  return new Uint8Array(buf);
}

export async function sampleFilesFor(auditId = 'qc-497'): Promise<File[]> {
  const report = await getAuditReport(auditId);
  return Promise.all(
    report.frames.map(async (frame) => {
      if (!frame.image_url) throw new Error(`Frame ${frame.index} has no image URL`);
      const data = await fetchFramePng(frame.image_url);
      return new File([data], frame.source_filename, { type: 'image/png', lastModified: Date.now() });
    }),
  );
}

const README = `Consent-Forensics // DarkPattern-Court — Sample Checkout Pack
==============================================================

Real reference case-study PNG frames exported from Supabase Storage.
Upload one folder at a time, in filename order, to run a full live audit:

  qc-497/     Quick-Commerce Basket Sneaking (Clause 2) + Drip Pricing (Clause 8)
  fin-enach/  Fintech Loan Forced Action (Clause 4) + DPDP Act Sec 6(4)
  ott-roach/  OTT Subscription Trap (Clause 5) + Confirm Shaming (Clause 3) + Interface Interference (Clause 6)

Accepted inputs: 2–6 PNG/JPG/WebP screenshots, or one MP4 screen recording (<= 30 MB).
`;

export async function buildSamplePackZip(): Promise<Blob> {
  const presets = await getPresets();
  const encoded = new TextEncoder().encode(README);
  const readmeBuf = new ArrayBuffer(encoded.byteLength);
  const readmeBytes = new Uint8Array(readmeBuf);
  readmeBytes.set(encoded);
  const now = new Date();
  const entries: ZipEntry[] = [{ name: 'README.txt', data: readmeBytes, date: now }];

  for (const preset of presets) {
    const report = await getAuditReport(preset.id);
    for (const frame of report.frames) {
      if (!frame.image_url) continue;
      const data = await fetchFramePng(frame.image_url);
      entries.push({
        name: `${preset.id}/${frame.source_filename}`,
        data,
        date: now,
      });
    }
  }
  return createZip(entries);
}

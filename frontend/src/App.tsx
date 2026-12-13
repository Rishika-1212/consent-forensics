import { useCallback, useEffect, useState } from 'react';
import { ArrowLeft, Compass } from 'lucide-react';
import BenchmarkModal from './components/BenchmarkModal';
import TopControlBar, { type LandingSection } from './components/TopControlBar';
import UploadModal from './components/UploadModal';
import { warmBackend } from './api/client';
import { useApiHealth } from './hooks/useAudit';
import { handleLinkClick, paths, useRoute } from './lib/router';
import AuditWorkspacePage from './pages/AuditWorkspacePage';
import DossierPage from './pages/DossierPage';
import LandingPage from './pages/LandingPage';

const BASE_TITLE = 'Consent-Forensics // DarkPattern-Court';

function NotFound({ path }: { path: string }) {
  return (
    <main className="mx-auto max-w-lg px-4 py-24 text-center">
      <Compass className="mx-auto h-10 w-10 text-ink-faint" aria-hidden />
      <h1 className="mt-4 text-xl font-semibold text-ink">Page not found</h1>
      <p className="mt-1 text-sm text-ink-muted">
        Nothing lives at <code className="font-mono">{path}</code>.
      </p>
      <a href={paths.landing()} onClick={(e) => handleLinkClick(e, paths.landing())} className="btn-primary mt-6">
        <ArrowLeft className="h-4 w-4" aria-hidden /> Back to audit intake
      </a>
    </main>
  );
}

export default function App() {
  const route = useRoute();
  const apiHealth = useApiHealth();
  const [uploadOpen, setUploadOpen] = useState(false);

  useEffect(() => {
    void warmBackend();
  }, []);
  const [benchmarkOpen, setBenchmarkOpen] = useState(false);

  const openUpload = useCallback(() => setUploadOpen(true), []);
  const closeUpload = useCallback(() => setUploadOpen(false), []);
  const openBenchmarks = useCallback(() => setBenchmarkOpen(true), []);
  const closeBenchmarks = useCallback(() => setBenchmarkOpen(false), []);

  const scrollToSection = useCallback((section: LandingSection) => {
    document.getElementById(section)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, []);

  useEffect(() => {
    if (route.name === 'landing') {
      document.title = BASE_TITLE;
      if (route.hash) window.requestAnimationFrame(() => document.getElementById(route.hash)?.scrollIntoView());
    } else if (route.name === 'audit' || route.name === 'dossier') {
      document.title = `${route.name === 'dossier' ? 'Dossier' : 'Audit'} ${route.auditId} · ${BASE_TITLE}`;
    } else {
      document.title = `Not found · ${BASE_TITLE}`;
    }
  }, [route]);

  const auditId = route.name === 'audit' || route.name === 'dossier' ? route.auditId : undefined;

  return (
    <div className="min-h-screen bg-paper">
      <a
        href="#main-content"
        className="sr-only z-[90] rounded-md bg-white px-3 py-2 text-sm font-semibold text-ink focus:not-sr-only focus:fixed focus:left-3 focus:top-3"
      >
        Skip to content
      </a>
      <TopControlBar
        variant={route.name === 'landing' || route.name === 'not-found' ? 'landing' : 'workbench'}
        apiHealth={apiHealth}
        activeAuditId={auditId}
        view={route.name === 'dossier' ? 'dossier' : 'audit'}
        onUpload={openUpload}
        onBenchmarks={openBenchmarks}
        onSection={scrollToSection}
      />
      <div id="main-content">
        {route.name === 'landing' && <LandingPage />}
        {route.name === 'audit' && <AuditWorkspacePage key={route.auditId} auditId={route.auditId} />}
        {route.name === 'dossier' && <DossierPage key={route.auditId} auditId={route.auditId} />}
        {route.name === 'not-found' && <NotFound path={route.path} />}
      </div>
      <UploadModal open={uploadOpen} onClose={closeUpload} />
      <BenchmarkModal open={benchmarkOpen} onClose={closeBenchmarks} />
    </div>
  );
}

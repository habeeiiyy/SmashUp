import { useEffect, useRef, useState } from 'react';
import { RefreshCw, Search, Globe } from 'lucide-react';
import { companiesAPI } from '../api';
import { Badge, Button, Card, Input, Toast, useFlash } from '../components';
import { CompanyLogo } from '../components/CompanyLogo';

const SOURCE_LABELS = {
  LOGO_DEV: 'Logo.dev',
  OFFICIAL_WEBSITE: 'Official Website',
  FAVICON: 'Favicon',
  ALTERNATIVE_PROVIDER: 'Alternative Provider',
  GENERATED: 'Initials Avatar',
};

export const CompaniesPage = () => {
  const [companyName, setCompanyName] = useState('');
  const [website, setWebsite] = useState('');
  const [companies, setCompanies] = useState([]);
  const [activeJob, setActiveJob] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [refreshingId, setRefreshingId] = useState(null);
  const { toasts, show, hide } = useFlash();
  const pollTimerRef = useRef(null);

  const fetchCompanies = async () => {
    try {
      const resp = await companiesAPI.list();
      setCompanies(Array.isArray(resp.data) ? resp.data : resp.data?.results || []);
    } catch {
      show('Failed to load companies', 'error');
    }
  };

  useEffect(() => {
    fetchCompanies();
    return () => {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    };
  }, []);

  const stopPolling = () => {
    if (pollTimerRef.current) {
      clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  };

  const startPollingJob = (jobId) => {
    stopPolling();
    pollTimerRef.current = setInterval(async () => {
      try {
        const resp = await companiesAPI.getJob(jobId);
        const job = resp.data;
        setActiveJob(job);

        if (
          job.status === 'COMPLETED' ||
          job.status === 'COMPLETED_PARTIAL' ||
          job.status === 'FAILED'
        ) {
          stopPolling();
          fetchCompanies();
          if (job.status === 'FAILED') {
            show(job.error_message || 'Company enrichment failed', 'error');
          } else {
            show(`Enrichment finished (${job.status})`, 'success');
          }
        }
      } catch {
        stopPolling();
      }
    }, 1500);
  };

  const handleEnrich = async (e) => {
    e.preventDefault();
    if (!companyName.trim()) return;
    setSubmitting(true);
    try {
      const payload = { company_name: companyName.trim() };
      if (website.trim()) payload.website = website.trim();
      const resp = await companiesAPI.enrich(payload);
      const job = resp.data;
      setActiveJob(job);
      setCompanyName('');
      setWebsite('');

      if (
        job.status === 'COMPLETED' ||
        job.status === 'COMPLETED_PARTIAL' ||
        job.status === 'FAILED'
      ) {
        fetchCompanies();
        show(`Enrichment finished (${job.status})`, job.status === 'FAILED' ? 'error' : 'success');
      } else {
        show('Company research started...', 'info');
        startPollingJob(job.id);
      }
    } catch (err) {
      show(err.response?.data || 'Failed to start company enrichment', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleRefreshLogo = async (companyId) => {
    setRefreshingId(companyId);
    try {
      const resp = await companiesAPI.refreshLogo(companyId);
      setCompanies((prev) => prev.map((c) => (c.id === companyId ? resp.data : c)));
      show('Logo refresh completed', 'success');
    } catch {
      show('Logo refresh failed', 'error');
    } finally {
      setRefreshingId(null);
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-5xl">
      {toasts.map((t) => (
        <Toast key={t.id} toast={t} onClose={hide} />
      ))}

      <div className="mb-6">
        <h1 className="text-xl font-semibold text-github-text">Company Intelligence</h1>
        <p className="text-sm text-github-secondaryText mt-1">
          Enrich companies and resolve verified logos with layered fallback.
        </p>
      </div>

      <Card className="p-5 mb-6">
        <form onSubmit={handleEnrich} className="grid grid-cols-1 md:grid-cols-3 gap-3 items-end">
          <div>
            <label className="label-github">Company Name</label>
            <Input
              type="text"
              placeholder="e.g. Stripe, OpenAI, Notion"
              value={companyName}
              onChange={(e) => setCompanyName(e.target.value)}
              required
            />
          </div>
          <div>
            <label className="label-github">Official Website (optional)</label>
            <Input
              type="url"
              placeholder="https://stripe.com"
              value={website}
              onChange={(e) => setWebsite(e.target.value)}
            />
          </div>
          <div>
            <Button type="submit" disabled={submitting} className="w-full">
              <Search size={15} className="mr-2" />
              {submitting ? 'Researching...' : 'Enrich Company'}
            </Button>
          </div>
        </form>

        {activeJob && (
          <div className="mt-4 pt-4 border-t border-github-border flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2">
              <span className="text-github-secondaryText">Latest Job:</span>
              <span className="font-medium text-github-text">{activeJob.input_company_name}</span>
              <Badge
                variant={
                  activeJob.status === 'COMPLETED'
                    ? 'green'
                    : activeJob.status === 'FAILED'
                    ? 'red'
                    : 'blue'
                }
              >
                {activeJob.status}
              </Badge>
            </div>
            {activeJob.missing_sections?.length > 0 && (
              <span className="text-github-secondaryText">
                Pending sections: {activeJob.missing_sections.join(', ')}
              </span>
            )}
          </div>
        )}
      </Card>

      {companies.length === 0 ? (
        <Card className="p-8 text-center text-sm text-github-secondaryText">
          No enriched companies yet. Submit a company name above to start.
        </Card>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {companies.map((company) => (
            <Card key={company.id} className="p-5 flex flex-col justify-between gap-4">
              <div className="flex flex-col items-start gap-3">
                <CompanyLogo
                  companyName={company.name}
                  logoUrl={company.logo_url}
                  logoSource={company.logo_source}
                  logoInitials={company.logo_initials}
                  size="lg"
                />

                <div className="w-full">
                  <h2 className="text-base font-semibold text-github-text break-words">
                    {company.name}
                  </h2>
                  {company.website && (
                    <a
                      href={company.website}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 text-xs text-github-blue hover:underline mt-0.5 break-all"
                    >
                      <Globe size={12} />
                      {company.domain || company.website}
                    </a>
                  )}
                </div>

                {company.description && (
                  <p className="text-xs text-github-secondaryText line-clamp-3">
                    {company.description}
                  </p>
                )}
              </div>

              <div className="pt-3 border-t border-github-border flex items-center justify-between gap-2">
                <Badge variant={company.logo_status === 'FOUND' ? 'green' : 'secondary'}>
                  {SOURCE_LABELS[company.logo_source] || company.logo_source || 'Initials'}
                </Badge>

                <button
                  type="button"
                  onClick={() => handleRefreshLogo(company.id)}
                  disabled={refreshingId === company.id}
                  className="inline-flex items-center gap-1 text-xs text-github-secondaryText hover:text-github-text disabled:opacity-50"
                  title="Refresh logo"
                >
                  <RefreshCw
                    size={12}
                    className={refreshingId === company.id ? 'animate-spin' : ''}
                  />
                  Refresh logo
                </button>
              </div>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
};

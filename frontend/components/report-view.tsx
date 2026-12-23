"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import {
  ApiError,
  deleteReport,
  getReport,
  reportExportUrl,
  rerunReport,
  switchReportLanguage,
  updateReportLink,
} from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import type {
  Claim,
  CoverageItem,
  FeatureStatus,
  PricingPlan,
  ReportResponse,
  SourceItem,
} from "@/lib/api/types";
import {
  clearManageToken,
  getManageToken,
  newIdempotencyKey,
} from "@/lib/manage";

type T = (zh: string, en: string) => string;

const SOURCE_TYPE_LABELS: Record<string, [string, string]> = {
  official: ["官网", "Official site"],
  pricing: ["定价页", "Pricing page"],
  reviews: ["用户评论", "Reviews"],
  social: ["社交媒体", "Social media"],
};

const COVERAGE_STATUS_LABELS: Record<string, [string, string]> = {
  ok: ["成功", "OK"],
  partial: ["部分成功", "Partial"],
  unavailable: ["不可用", "Unavailable"],
  no_data: ["无数据", "No data"],
};

const COVERAGE_STATUS_STYLES: Record<string, string> = {
  ok: "bg-green-100 text-green-800",
  partial: "bg-yellow-100 text-yellow-800",
  unavailable: "bg-red-100 text-red-800",
  no_data: "bg-gray-100 text-gray-700",
};

const BILLING_PERIOD_LABELS: Record<string, [string, string]> = {
  month: ["按月", "Monthly"],
  year: ["按年", "Yearly"],
  one_time: ["一次性", "One-time"],
  custom: ["定制", "Custom"],
  unknown: ["未知", "Unknown"],
};

const UNIT_LABELS: Record<string, [string, string]> = {
  seat: ["每席位", "Per seat"],
  flat: ["固定总价", "Flat"],
  usage: ["按用量", "Usage-based"],
  unknown: ["未知", "Unknown"],
};

const FEATURE_STATUS_LABELS: Record<FeatureStatus, [string, string]> = {
  supported: ["支持", "Supported"],
  partial: ["部分支持", "Partial"],
  unsupported: ["不支持", "Not supported"],
  unknown: ["未知", "Unknown"],
};

const FEATURE_STATUS_STYLES: Record<FeatureStatus, string> = {
  supported: "bg-green-100 text-green-800",
  partial: "bg-yellow-100 text-yellow-800",
  unsupported: "bg-red-100 text-red-800",
  unknown: "bg-gray-100 text-gray-700",
};

const MENTION_LABELS: Record<string, [string, string]> = {
  high: ["高", "High"],
  medium: ["中", "Medium"],
  low: ["低", "Low"],
  unknown: ["未知", "Unknown"],
};

const SENTIMENT_LABELS: Record<string, [string, string]> = {
  positive: ["正面", "Positive"],
  mixed: ["混合", "Mixed"],
  negative: ["负面", "Negative"],
  unknown: ["未知", "Unknown"],
};

function pick(pair: [string, string], lang: "zh" | "en"): string {
  return lang === "en" ? pair[1] : pair[0];
}

function formatUtc(value: string | null): string {
  if (!value) return "—";
  const hasZone = /(Z|[+-]\d{2}:?\d{2})$/.test(value);
  const date = new Date(hasZone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  return `${date.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

function formatPrice(plan: PricingPlan): string {
  if (plan.price === null || plan.price === undefined) return "—";
  const currency = plan.currency ? `${plan.currency} ` : "";
  return `${currency}${plan.price}`;
}

function formatNormalized(plan: PricingPlan, lang: "zh" | "en"): string {
  if (plan.normalized_monthly_per_seat === null) return "—";
  const currency = plan.currency ? `${plan.currency} ` : "";
  return `${currency}${plan.normalized_monthly_per_seat.toFixed(2)} ${
    lang === "en" ? "/ seat / mo" : "/ 席位 / 月"
  }`;
}

function formatTrial(trial: boolean | null, lang: "zh" | "en"): string {
  if (trial === null || trial === undefined) return lang === "en" ? "Not mentioned" : "未提及";
  return trial ? (lang === "en" ? "Yes" : "有") : lang === "en" ? "No" : "无";
}

function Citation({
  id,
  sourcesById,
}: {
  id: string;
  sourcesById: Map<string, SourceItem>;
}) {
  const source = sourcesById.get(id);
  if (!source) return <span className="text-xs text-gray-500">[{id}]</span>;
  return (
    <a
      href={`#source-${id}`}
      className="inline-block rounded border border-blue-200 bg-blue-50 px-1.5 py-0.5 text-xs text-blue-800 hover:bg-blue-100 focus:outline-none focus:ring-2 focus:ring-blue-400"
      title={`${source.title ?? source.url} (${formatUtc(source.fetched_at)})`}
      aria-label={`Source ${id}: ${source.title ?? source.url}`}
    >
      [{id}]
    </a>
  );
}

function Citations({
  ids,
  sourcesById,
}: {
  ids: string[];
  sourcesById: Map<string, SourceItem>;
}) {
  if (ids.length === 0) return null;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {ids.map((id) => (
        <Citation key={id} id={id} sourcesById={sourcesById} />
      ))}
    </span>
  );
}

function ClaimView({
  claim,
  sourcesById,
  t,
}: {
  claim: Claim;
  sourcesById: Map<string, SourceItem>;
  t: T;
}) {
  const isInference = claim.claim_type === "inference";
  return (
    <div
      className={`rounded-md border p-2 text-sm ${
        isInference ? "border-purple-200 bg-purple-50" : "border-gray-200 bg-white"
      }`}
    >
      <p className="flex flex-wrap items-center gap-1.5">
        <span
          className={`rounded px-1.5 py-0.5 text-xs font-medium ${
            isInference ? "bg-purple-200 text-purple-900" : "bg-gray-200 text-gray-800"
          }`}
        >
          {isInference ? t("推断", "Inference") : t("事实", "Fact")}
        </span>
        {claim.confidence === "low" && (
          <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-900">
            {t("低置信度", "Low confidence")}
          </span>
        )}
        <Citations ids={claim.citations} sourcesById={sourcesById} />
      </p>
      <p className="mt-1.5 text-gray-900">{claim.statement}</p>
      {claim.basis && (
        <p className="mt-1 text-xs text-gray-600">
          {t("依据：", "Basis: ")}
          {claim.basis}
        </p>
      )}
    </div>
  );
}

function SectionPlaceholder({ text }: { text: string }) {
  return (
    <p className="rounded-md border border-dashed border-gray-300 p-4 text-sm text-gray-600">
      {text}
    </p>
  );
}

export function ReportView({ token }: { token: string }) {
  const router = useRouter();
  const [report, setReport] = useState<ReportResponse | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);

  const [manageToken, setManageToken] = useState<string | null>(null);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [rerunning, setRerunning] = useState(false);
  const [switchingLang, setSwitchingLang] = useState(false);
  const [updatingLink, setUpdatingLink] = useState(false);
  const [linkRevoked, setLinkRevoked] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await getReport(token);
      setReport(data);
      setManageToken(getManageToken(data.report_id));
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!confirmingDelete) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setConfirmingDelete(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmingDelete]);

  if (loading) {
    return (
      <main className="mx-auto max-w-5xl px-4 py-10" aria-busy="true">
        <div className="h-8 w-64 animate-pulse rounded bg-gray-200" />
        <div className="mt-4 h-4 w-96 max-w-full animate-pulse rounded bg-gray-200" />
        <div className="mt-8 space-y-3">
          <div className="h-4 w-full animate-pulse rounded bg-gray-200" />
          <div className="h-4 w-5/6 animate-pulse rounded bg-gray-200" />
          <div className="h-4 w-4/6 animate-pulse rounded bg-gray-200" />
        </div>
        <p className="mt-6 text-sm text-gray-600" role="status">
          Loading report…
        </p>
      </main>
    );
  }

  if (error || !report) {
    const isExpired = error instanceof ApiError && error.code === "ERR_SHARE_LINK_EXPIRED";
    const isNotFound = error instanceof ApiError && error.code === "ERR_REPORT_NOT_FOUND";
    return (
      <main className="mx-auto max-w-2xl px-4 py-10">
        <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-5 text-red-800">
          <h1 className="text-lg font-semibold">
            {isExpired
              ? "报告链接已失效 / Report link expired"
              : isNotFound
                ? "报告不存在 / Report not found"
                : "报告加载失败 / Failed to load report"}
          </h1>
          <p className="mt-2 text-sm">{errorMessage(error)}</p>
          {!isExpired && !isNotFound && (
            <button
              type="button"
              onClick={() => void load()}
              className="mt-3 rounded-md border border-red-400 px-4 py-1.5 text-sm hover:bg-red-100 focus:outline-none focus:ring-2 focus:ring-red-400"
            >
              重试 / Retry
            </button>
          )}
        </div>
      </main>
    );
  }

  const { content } = report;
  const lang: "zh" | "en" = content.language === "en" ? "en" : "zh";
  const t: T = (zh, en) => (lang === "en" ? en : zh);

  const { subject, competitors, sections } = content;
  const scopeNames = new Map<string, string>([["main", subject.name]]);
  for (const competitor of competitors) {
    scopeNames.set(competitor.key, competitor.name);
  }
  const scopeLabel = (key: string) => scopeNames.get(key) ?? key;
  const scopeKeys = ["main", ...competitors.map((c) => c.key)];
  const sourcesById = new Map(sections.sources.map((source) => [source.id, source]));

  const features = sections.features;
  const matrix = features?.matrix ?? [];
  const samples: FeatureStatus[] = ["supported", "partial", "unsupported", "unknown"];

  // ---------------------------------------------------------------- 管理操作
  async function handleDelete() {
    if (!report || !manageToken || deleting) return;
    setDeleting(true);
    setActionError(null);
    try {
      await deleteReport(token, manageToken);
      clearManageToken(report.report_id);
      router.push("/history");
    } catch (err) {
      setActionError(errorMessage(err));
      setConfirmingDelete(false);
    } finally {
      setDeleting(false);
    }
  }

  async function handleRerun() {
    if (!report || !manageToken || rerunning) return;
    setRerunning(true);
    setActionError(null);
    try {
      const response = await rerunReport(token, manageToken, newIdempotencyKey());
      if (response.job_token) router.push(`/jobs/${response.job_token}`);
      else setActionError(t("任务已提交，请稍后查看", "Task submitted, please check later"));
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setRerunning(false);
    }
  }

  async function handleSetExpiry(days: number) {
    if (!manageToken || updatingLink) return;
    setUpdatingLink(true);
    setActionError(null);
    setNotice(null);
    try {
      const expiresAt = new Date(Date.now() + days * 24 * 3600 * 1000).toISOString();
      await updateReportLink(token, manageToken, { expires_at: expiresAt });
      setNotice(
        t(`访问有效期已设置为 ${days} 天`, `Link expiry updated to ${days} days`),
      );
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setUpdatingLink(false);
    }
  }

  async function handleRegenerateLink() {
    if (!manageToken || updatingLink) return;
    setUpdatingLink(true);
    setActionError(null);
    setNotice(null);
    try {
      const result = await updateReportLink(token, manageToken, {
        regenerate_access_link: true,
      });
      setLinkRevoked(false);
      if (result.access_token) {
        setNotice(t("已生成新的访问链接，旧链接已失效", "New access link generated; the old link is now invalid"));
        router.replace(`/r/${result.access_token}`);
      }
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setUpdatingLink(false);
    }
  }

  async function handleRevokeLink() {
    if (!manageToken || updatingLink) return;
    setUpdatingLink(true);
    setActionError(null);
    setNotice(null);
    try {
      await updateReportLink(token, manageToken, { revoke: true });
      setLinkRevoked(true);
      setNotice(t("访问链接已撤销，持有旧链接者将无法查看", "Access link revoked; anyone with the old link can no longer view the report"));
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setUpdatingLink(false);
    }
  }

  async function handleSwitchLanguage(target: "zh" | "en") {
    if (!report || switchingLang || target === lang) return;
    setSwitchingLang(true);
    setActionError(null);
    try {
      const updated = await switchReportLanguage(token, target, manageToken);
      setReport(updated);
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setSwitchingLang(false);
    }
  }

  return (
    <main className="mx-auto max-w-5xl px-4 py-10">
      <header className="mb-4 flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">
            {lang === "en"
              ? `${subject.name} Competitor Analysis Report`
              : `${subject.name} 竞品分析报告`}
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            {t("生成时间：", "Generated: ")}
            {formatUtc(content.generated_at)} · schema v{content.schema_version}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void handleSwitchLanguage(lang === "zh" ? "en" : "zh")}
            disabled={switchingLang}
            className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-60"
          >
            {switchingLang ? "…" : lang === "zh" ? "English" : "中文"}
          </button>
          <details className="relative">
            <summary className="cursor-pointer list-none rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400">
              {t("导出 ▾", "Export ▾")}
            </summary>
            <div className="absolute right-0 z-20 mt-1 flex w-32 flex-col rounded-md border border-gray-200 bg-white p-1 shadow">
              {(["md", "pdf", "json"] as const).map((fmt) => (
                <a
                  key={fmt}
                  href={reportExportUrl(token, fmt)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="rounded px-2 py-1 text-sm hover:bg-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-400"
                >
                  {fmt.toUpperCase()}
                </a>
              ))}
            </div>
          </details>
          {manageToken && (
            <>
              <button
                type="button"
                onClick={handleRerun}
                disabled={rerunning}
                className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-60"
              >
                {rerunning ? "…" : t("重新生成", "Rerun")}
              </button>
              <button
                type="button"
                onClick={() => setConfirmingDelete(true)}
                className="rounded-md border border-red-300 px-3 py-1.5 text-sm text-red-700 hover:bg-red-50 focus:outline-none focus:ring-2 focus:ring-red-400"
              >
                {t("删除报告", "Delete")}
              </button>
            </>
          )}
        </div>
      </header>

      {manageToken && (
        <section aria-label={t("链接管理", "Link management")} className="mb-4 rounded-md border border-gray-200 p-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{t("链接管理：", "Link: ")}</span>
            <button
              type="button"
              disabled={updatingLink}
              onClick={() => void handleSetExpiry(7)}
              className="rounded border border-gray-300 px-2 py-1 text-xs hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
            >
              {t("有效期 7 天", "Expire in 7 days")}
            </button>
            <button
              type="button"
              disabled={updatingLink}
              onClick={() => void handleSetExpiry(30)}
              className="rounded border border-gray-300 px-2 py-1 text-xs hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
            >
              {t("有效期 30 天", "Expire in 30 days")}
            </button>
            <button
              type="button"
              disabled={updatingLink}
              onClick={() => void handleRegenerateLink()}
              className="rounded border border-gray-300 px-2 py-1 text-xs hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
            >
              {t("重新生成链接", "Regenerate link")}
            </button>
            <button
              type="button"
              disabled={updatingLink || linkRevoked}
              onClick={() => void handleRevokeLink()}
              className="rounded border border-red-300 px-2 py-1 text-xs text-red-700 hover:bg-red-50 focus:outline-none focus:ring-2 focus:ring-red-400 disabled:opacity-50"
            >
              {linkRevoked ? t("链接已撤销", "Link revoked") : t("撤销链接", "Revoke link")}
            </button>
          </div>
          <p className="mt-1 text-xs text-gray-500">
            {t(
              "分享链接为只读访问；链接失效或被撤销后访问将显示过期提示。",
              "The share link grants read-only access; expired or revoked links show an expiration notice.",
            )}
          </p>
        </section>
      )}

      {notice && (
        <div role="status" className="mb-4 rounded-md border border-blue-200 bg-blue-50 px-4 py-2 text-sm text-blue-900">
          {notice}
        </div>
      )}
      {actionError && (
        <div role="alert" className="mb-4 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800">
          {actionError}
        </div>
      )}

      {confirmingDelete && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="delete-dialog-title"
          className="mb-6 rounded-md border border-red-300 bg-red-50 p-4"
        >
          <h2 id="delete-dialog-title" className="font-medium text-red-900">
            {t("确认删除这份报告？", "Delete this report?")}
          </h2>
          <p className="mt-1 text-sm text-red-800">
            {t("删除后报告链接立即失效，且无法恢复。", "The report link will stop working immediately and cannot be restored.")}
          </p>
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              autoFocus
              onClick={() => setConfirmingDelete(false)}
              disabled={deleting}
              className="rounded-md border border-gray-300 bg-white px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
            >
              {t("取消", "Cancel")}
            </button>
            <button
              type="button"
              onClick={() => void handleDelete()}
              disabled={deleting}
              className="rounded-md bg-red-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-red-700 focus:outline-none focus:ring-2 focus:ring-red-400 disabled:opacity-60"
            >
              {deleting ? "…" : t("确认删除", "Confirm delete")}
            </button>
          </div>
        </div>
      )}

      <nav aria-label={t("报告目录", "Report contents")} className="mb-8 rounded-md border border-gray-200 p-3">
        <ul className="flex flex-wrap gap-x-4 gap-y-2 text-sm">
          {[
            ["overview", t("总览与定位", "Overview & positioning")],
            ["features", t("功能矩阵", "Feature matrix")],
            ["pricing", t("定价对比", "Pricing")],
            ["reviews", t("用户口碑", "Reviews")],
            ["social", t("社交讨论", "Social")],
            ["swot", t("优劣势", "Strengths & weaknesses")],
            ["opportunities", t("差异化机会", "Opportunities")],
            ...(sections.custom_dimensions?.length
              ? ([["custom", t("自定义维度", "Custom dimensions")]] as [string, string][])
              : []),
            ["coverage", t("数据覆盖", "Data coverage")],
            ["sources", t("来源清单", "Sources")],
          ].map(([id, label]) => (
            <li key={id}>
              <a href={`#${id}`} className="text-blue-700 underline hover:text-blue-900">
                {label}
              </a>
            </li>
          ))}
        </ul>
      </nav>

      {/* 总览与定位 */}
      <section id="overview" aria-labelledby="overview-heading" className="mb-10">
        <h2 id="overview-heading" className="mb-3 text-xl font-semibold">
          {t("总览与定位", "Overview & positioning")}
        </h2>
        <div className="mb-4 grid gap-3 sm:grid-cols-2">
          <article className="rounded-md border border-gray-200 p-4">
            <h3 className="font-medium">
              {subject.name}（{t("主产品", "Main product")}）
            </h3>
            {subject.website_url && (
              <p className="mt-1 break-all text-sm text-gray-600">{subject.website_url}</p>
            )}
            {subject.category && (
              <p className="mt-1 text-sm text-gray-600">
                {t("类别：", "Category: ")}
                {subject.category}
              </p>
            )}
            {subject.one_liner && <p className="mt-1 text-sm text-gray-600">{subject.one_liner}</p>}
          </article>
          {competitors.map((competitor) => (
            <article key={competitor.key} className="rounded-md border border-gray-200 p-4">
              <h3 className="font-medium">{competitor.name}</h3>
              {competitor.website_url && (
                <p className="mt-1 break-all text-sm text-gray-600">{competitor.website_url}</p>
              )}
            </article>
          ))}
        </div>

        <h3 className="mb-2 text-base font-medium">{t("关键差异摘要", "Key differences")}</h3>
        {sections.overview?.summary ? (
          <ClaimView claim={sections.overview.summary} sourcesById={sourcesById} t={t} />
        ) : (
          <SectionPlaceholder text={t("该报告未包含总览摘要。", "This report does not include an overview summary.")} />
        )}

        <h3 className="mb-2 mt-5 text-base font-medium">{t("定位与目标用户", "Positioning & target users")}</h3>
        {sections.positioning?.items?.length ? (
          <ul className="space-y-2">
            {sections.positioning.items.map((item) => (
              <li key={item.scope_key} className="rounded-md border border-gray-200 p-3">
                <p className="text-sm font-medium">{scopeLabel(item.scope_key)}</p>
                {item.target_users.length > 0 && (
                  <p className="mt-1 text-sm text-gray-600">
                    {t("目标用户：", "Target users: ")}
                    {item.target_users.join(lang === "en" ? ", " : "、")}
                  </p>
                )}
                <div className="mt-2">
                  <ClaimView
                    claim={{
                      statement: item.statement,
                      claim_type: item.claim_type,
                      confidence: item.confidence,
                      citations: item.citations,
                    }}
                    sourcesById={sourcesById}
                    t={t}
                  />
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <SectionPlaceholder text={t("数据不足：未生成定位对比。", "Insufficient data: no positioning comparison was generated.")} />
        )}
      </section>

      {/* 功能矩阵 */}
      <section id="features" aria-labelledby="features-heading" className="mb-10">
        <h2 id="features-heading" className="mb-3 text-xl font-semibold">
          {t("核心功能与差异点", "Core features & differentiation")}
        </h2>
        {features && matrix.length > 0 ? (
          <>
            <p className="mb-2 text-xs text-gray-600">
              {t(
                `共 ${features.categories.length} 个功能类目；“未知”表示官网与定价页未披露，不代表不支持。`,
                `${features.categories.length} feature categories; "Unknown" means not disclosed by official/pricing pages, not unsupported.`,
              )}
            </p>
            <div className="overflow-x-auto rounded-md border border-gray-200">
              <table className="min-w-[680px] w-full border-collapse text-sm">
                <caption className="sr-only">{t("功能矩阵：行=功能，列=产品", "Feature matrix: rows=features, columns=products")}</caption>
                <thead className="bg-gray-50">
                  <tr>
                    <th scope="col" className="sticky left-0 z-10 border-b border-gray-200 bg-gray-50 px-3 py-2 text-left font-medium">
                      {t("功能", "Feature")}
                    </th>
                    {scopeKeys.map((key) => (
                      <th key={key} scope="col" className="border-b border-gray-200 px-3 py-2 text-left font-medium">
                        {scopeLabel(key)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {matrix.map((row, index) => (
                    <tr key={`${row.category}-${row.feature}-${index}`} className="border-b border-gray-100 last:border-b-0">
                      <th scope="row" className="sticky left-0 z-10 bg-white px-3 py-2 text-left font-normal">
                        <span className="block font-medium">{row.feature}</span>
                        <span className="block text-xs text-gray-500">{row.category}</span>
                      </th>
                      {scopeKeys.map((key) => {
                        const status: FeatureStatus = row.values[key] ?? "unknown";
                        return (
                          <td key={key} className="px-3 py-2 align-top">
                            <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${FEATURE_STATUS_STYLES[status]}`}>
                              {pick(FEATURE_STATUS_LABELS[status], lang)}
                            </span>
                            <span className="mt-1 block">
                              <Citations ids={row.evidence[key] ?? []} sourcesById={sourcesById} />
                            </span>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-2 flex flex-wrap gap-3 text-xs text-gray-600">
              {samples.map((status) => (
                <span key={status}>
                  {pick(FEATURE_STATUS_LABELS[status], lang)}：
                  <span className={`rounded-full px-2 py-0.5 ${FEATURE_STATUS_STYLES[status]}`}>{status}</span>
                </span>
              ))}
            </p>
          </>
        ) : (
          <SectionPlaceholder text={t("数据不足：未抽取到可对比的功能信息。", "Insufficient data: no comparable feature information was extracted.")} />
        )}
      </section>

      {/* 定价对比 */}
      <section id="pricing" aria-labelledby="pricing-heading" className="mb-10">
        <h2 id="pricing-heading" className="mb-3 text-xl font-semibold">
          {t("定价对比", "Pricing comparison")}
        </h2>
        {sections.pricing.plans.length === 0 ? (
          <SectionPlaceholder text={t("暂未获取到任何定价信息，请查看下方“数据覆盖”。", "No pricing information was collected; see Data coverage below.")} />
        ) : (
          <>
            <div className="overflow-x-auto rounded-md border border-gray-200">
              <table className="min-w-[760px] w-full border-collapse text-sm">
                <caption className="sr-only">{t("各产品定价档位对比", "Pricing plan comparison across products")}</caption>
                <thead className="bg-gray-50">
                  <tr>
                    {[
                      t("产品", "Product"),
                      t("档位", "Plan"),
                      t("价格", "Price"),
                      t("计费周期", "Billing period"),
                      t("计价单位", "Unit"),
                      t("折合每席位/月", "Normalized / seat / mo"),
                      t("核心限制", "Limits"),
                      t("免费试用", "Free trial"),
                      t("来源", "Sources"),
                    ].map((label, cellIndex) => (
                      <th
                        key={label}
                        scope="col"
                        className={
                          cellIndex === 0
                            ? "sticky left-0 z-10 border-b border-gray-200 bg-gray-50 px-3 py-2 text-left font-medium"
                            : "border-b border-gray-200 px-3 py-2 text-left font-medium"
                        }
                      >
                        {label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {sections.pricing.plans.map((plan, index) => (
                    <tr key={`${plan.scope_key}-${plan.plan_name}-${index}`} className="border-b border-gray-100 last:border-b-0">
                      <th scope="row" className="sticky left-0 z-10 bg-white px-3 py-2 text-left font-medium">
                        {scopeLabel(plan.scope_key)}
                      </th>
                      <td className="px-3 py-2">{plan.plan_name || t("未披露", "Not disclosed")}</td>
                      <td className="whitespace-nowrap px-3 py-2">
                        {plan.price === null ? t("未披露", "Not disclosed") : formatPrice(plan)}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2">
                        {plan.billing_period ? pick(BILLING_PERIOD_LABELS[plan.billing_period] ?? [plan.billing_period, plan.billing_period], lang) : "—"}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2">
                        {plan.unit ? pick(UNIT_LABELS[plan.unit] ?? [plan.unit, plan.unit], lang) : "—"}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2">{formatNormalized(plan, lang)}</td>
                      <td className="px-3 py-2">{plan.limits ?? "—"}</td>
                      <td className="whitespace-nowrap px-3 py-2">{formatTrial(plan.trial, lang)}</td>
                      <td className="whitespace-nowrap px-3 py-2">
                        {plan.source_ids.length === 0 ? (
                          <span className="text-xs text-gray-500">{t("无引用", "No citation")}</span>
                        ) : (
                          <Citations ids={plan.source_ids} sourcesById={sourcesById} />
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {sections.pricing.notes.length > 0 && (
              <ul className="mt-3 space-y-2">
                {sections.pricing.notes.map((claim, index) => (
                  <li key={index}>
                    <ClaimView claim={claim} sourcesById={sourcesById} t={t} />
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </section>

      {/* 用户口碑 */}
      <section id="reviews" aria-labelledby="reviews-heading" className="mb-10">
        <h2 id="reviews-heading" className="mb-3 text-xl font-semibold">
          {t("用户口碑", "User reviews")}
        </h2>
        {sections.reviews?.items?.length ? (
          <div className="grid gap-4 sm:grid-cols-2">
            {sections.reviews.items.map((item) => (
              <article key={item.scope_key} className="rounded-md border border-gray-200 p-4">
                <h3 className="font-medium">{scopeLabel(item.scope_key)}</h3>
                <p className="mt-1 text-sm text-gray-600">
                  {t("平台：", "Platforms: ")}
                  {item.platform || "—"}
                </p>
                <p className="mt-1 text-sm">
                  {t("评分：", "Rating: ")}
                  {item.rating !== null ? `${item.rating} / 5` : t("未披露", "Not disclosed")}
                  {item.review_count !== null && ` (${item.review_count.toLocaleString()}) `}
                  <Citations ids={item.source_ids} sourcesById={sourcesById} />
                </p>
                <div className="mt-3">
                  <h4 className="text-sm font-medium text-green-800">{t("好评主题", "Top praises")}</h4>
                  {item.pros.length === 0 ? (
                    <p className="text-xs text-gray-600">{t("数据不足", "Insufficient data")}</p>
                  ) : (
                    <ul className="mt-1 space-y-1 text-sm">
                      {item.pros.map((theme, index) => (
                        <li key={index}>
                          <span className="font-medium">{theme.theme}</span>{" "}
                          <Citations ids={theme.citations} sourcesById={sourcesById} />
                          {theme.excerpt && <span className="block text-xs text-gray-600">“{theme.excerpt}”</span>}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
                <div className="mt-3">
                  <h4 className="text-sm font-medium text-red-800">{t("差评主题", "Top complaints")}</h4>
                  {item.cons.length === 0 ? (
                    <p className="text-xs text-gray-600">{t("数据不足", "Insufficient data")}</p>
                  ) : (
                    <ul className="mt-1 space-y-1 text-sm">
                      {item.cons.map((theme, index) => (
                        <li key={index}>
                          <span className="font-medium">{theme.theme}</span>{" "}
                          <Citations ids={theme.citations} sourcesById={sourcesById} />
                          {theme.excerpt && <span className="block text-xs text-gray-600">“{theme.excerpt}”</span>}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </article>
            ))}
          </div>
        ) : (
          <SectionPlaceholder text={t("数据不足：未获取到用户评论数据。", "Insufficient data: no user review data was collected.")} />
        )}
      </section>

      {/* 社交讨论 */}
      <section id="social" aria-labelledby="social-heading" className="mb-10">
        <h2 id="social-heading" className="mb-3 text-xl font-semibold">
          {t("社交讨论", "Social discussions")}
        </h2>
        {sections.social?.items?.length ? (
          <div className="grid gap-4 sm:grid-cols-2">
            {sections.social.items.map((item) => (
              <article key={item.scope_key} className="rounded-md border border-gray-200 p-4">
                <h3 className="font-medium">{scopeLabel(item.scope_key)}</h3>
                <p className="mt-1 text-sm text-gray-600">
                  {t("平台：", "Platforms: ")}
                  {item.platform || "—"} · {t("讨论量级：", "Mentions: ")}
                  {pick(MENTION_LABELS[item.mention_level] ?? [item.mention_level, item.mention_level], lang)} ·{" "}
                  {t("情绪倾向：", "Sentiment: ")}
                  {pick(SENTIMENT_LABELS[item.sentiment] ?? [item.sentiment, item.sentiment], lang)}{" "}
                  <Citations ids={item.source_ids} sourcesById={sourcesById} />
                </p>
                {item.topics.length === 0 ? (
                  <p className="mt-2 text-xs text-gray-600">{t("数据不足", "Insufficient data")}</p>
                ) : (
                  <ul className="mt-2 space-y-1 text-sm">
                    {item.topics.map((topic, index) => (
                      <li key={index}>
                        <span className="font-medium">{topic.topic}</span>{" "}
                        <Citations ids={topic.citations} sourcesById={sourcesById} />
                        {topic.summary && <span className="block text-xs text-gray-700">{topic.summary}</span>}
                      </li>
                    ))}
                  </ul>
                )}
              </article>
            ))}
          </div>
        ) : (
          <SectionPlaceholder text={t("数据不足：未获取到社交讨论数据。", "Insufficient data: no social discussion data was collected.")} />
        )}
      </section>

      {/* 优劣势 */}
      <section id="swot" aria-labelledby="swot-heading" className="mb-10">
        <h2 id="swot-heading" className="mb-3 text-xl font-semibold">
          {t("各竞品优劣势", "Strengths & weaknesses")}
        </h2>
        {sections.swot?.items?.length ? (
          <div className="space-y-4">
            {sections.swot.items.map((item) => (
              <article key={item.scope_key} className="rounded-md border border-gray-200 p-4">
                <h3 className="font-medium">{scopeLabel(item.scope_key)}</h3>
                <div className="mt-2 grid gap-4 sm:grid-cols-2">
                  <div>
                    <h4 className="mb-1 text-sm font-medium text-green-800">{t("优势", "Strengths")}</h4>
                    {item.strengths.length === 0 ? (
                      <p className="text-xs text-gray-600">{t("证据不足", "Insufficient evidence")}</p>
                    ) : (
                      <ul className="space-y-2">
                        {item.strengths.map((claim, index) => (
                          <li key={index}>
                            <ClaimView claim={claim} sourcesById={sourcesById} t={t} />
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                  <div>
                    <h4 className="mb-1 text-sm font-medium text-red-800">{t("劣势", "Weaknesses")}</h4>
                    {item.weaknesses.length === 0 ? (
                      <p className="text-xs text-gray-600">{t("证据不足", "Insufficient evidence")}</p>
                    ) : (
                      <ul className="space-y-2">
                        {item.weaknesses.map((claim, index) => (
                          <li key={index}>
                            <ClaimView claim={claim} sourcesById={sourcesById} t={t} />
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>
                {item.note && (
                  <p className="mt-3 rounded bg-amber-50 px-3 py-2 text-xs text-amber-900">{item.note}</p>
                )}
              </article>
            ))}
          </div>
        ) : (
          <SectionPlaceholder text={t("数据不足：未生成优劣势总结。", "Insufficient data: no strengths/weaknesses summary was generated.")} />
        )}
      </section>

      {/* 差异化机会 */}
      <section id="opportunities" aria-labelledby="opportunities-heading" className="mb-10">
        <h2 id="opportunities-heading" className="mb-3 text-xl font-semibold">
          {t("差异化机会与建议", "Differentiation opportunities")}
        </h2>
        {sections.opportunities?.length ? (
          <ol className="space-y-3">
            {sections.opportunities.map((opportunity, index) => (
              <li key={index}>
                <h3 className="mb-1 text-base font-medium">
                  {index + 1}. {opportunity.title}
                </h3>
                <ClaimView claim={opportunity} sourcesById={sourcesById} t={t} />
              </li>
            ))}
          </ol>
        ) : (
          <SectionPlaceholder text={t("数据不足：未生成差异化机会建议。", "Insufficient data: no opportunities were generated.")} />
        )}
      </section>

      {/* 自定义维度 */}
      {sections.custom_dimensions && sections.custom_dimensions.length > 0 && (
        <section id="custom" aria-labelledby="custom-heading" className="mb-10">
          <h2 id="custom-heading" className="mb-3 text-xl font-semibold">
            {t("自定义分析维度", "Custom analysis dimensions")}
          </h2>
          <div className="space-y-4">
            {sections.custom_dimensions.map((item, index) => (
              <article key={`${item.name}-${index}`} className="rounded-md border border-gray-200 p-4">
                <h3 className="font-medium">{item.name}</h3>
                {item.description && (
                  <p className="mt-1 text-sm text-gray-600">{item.description}</p>
                )}
                <div className="mt-2 space-y-2">
                  {item.data_sufficient && item.findings.length > 0 ? (
                    item.findings.map((finding, findingIndex) => (
                      <ClaimView key={findingIndex} claim={finding} sourcesById={sourcesById} t={t} />
                    ))
                  ) : (
                    <p className="rounded-md border border-dashed border-gray-300 p-3 text-sm text-gray-600">
                      {item.note || t("数据不足", "Insufficient data")}
                    </p>
                  )}
                </div>
                {item.data_sufficient && item.note && (
                  <p className="mt-2 text-xs text-gray-600">{item.note}</p>
                )}
              </article>
            ))}
          </div>
        </section>
      )}

      {/* 数据覆盖 */}
      <section id="coverage" aria-labelledby="coverage-heading" className="mb-10">
        <h2 id="coverage-heading" className="mb-3 text-xl font-semibold">
          {t("数据覆盖", "Data coverage")}
        </h2>
        <p className="mb-2 text-xs text-gray-600">
          {t(
            "抓取时间均为 UTC；同一竞品同一来源默认 72 小时内复用缓存并保留原始抓取时间（选择“强制刷新”除外）。",
            "Fetch times are UTC; identical competitor/source results are reused from cache for 72h preserving the original fetch time (unless force refresh is selected).",
          )}
        </p>
        <div className="overflow-x-auto rounded-md border border-gray-200">
          <table className="min-w-[640px] w-full border-collapse text-sm">
            <caption className="sr-only">{t("各产品在各来源上的采集状态", "Collection status per product and source")}</caption>
            <thead className="bg-gray-50">
              <tr>
                {[
                  t("产品", "Product"),
                  t("来源", "Source"),
                  t("状态", "Status"),
                  t("页面", "Page"),
                  t("抓取时间", "Fetched at"),
                ].map((label) => (
                  <th key={label} scope="col" className="border-b border-gray-200 px-3 py-2 text-left font-medium">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sections.coverage.map((item: CoverageItem, index) => (
                <tr key={`${item.scope_key}-${item.source_type}-${item.platform}-${index}`} className="border-b border-gray-100 last:border-b-0">
                  <th scope="row" className="px-3 py-2 text-left font-medium">
                    {scopeLabel(item.scope_key)}
                  </th>
                  <td className="px-3 py-2">
                    {pick(SOURCE_TYPE_LABELS[item.source_type] ?? [item.source_type, item.source_type], lang)}
                    <span className="text-xs text-gray-500"> · {item.platform}</span>
                  </td>
                  <td className="px-3 py-2">
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${COVERAGE_STATUS_STYLES[item.status] ?? "bg-gray-100 text-gray-700"}`}>
                      {pick(COVERAGE_STATUS_LABELS[item.status] ?? [item.status, item.status], lang)}
                    </span>
                  </td>
                  <td className="max-w-[260px] truncate px-3 py-2">
                    {item.url ? (
                      <a href={item.url} target="_blank" rel="noopener noreferrer nofollow" className="text-blue-700 underline hover:text-blue-900">
                        {item.url}
                      </a>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2">{formatUtc(item.fetched_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* 来源清单 */}
      <section id="sources" aria-labelledby="sources-heading" className="mb-10">
        <h2 id="sources-heading" className="mb-3 text-xl font-semibold">
          {t("来源清单", "Sources")}
        </h2>
        {sections.sources.length === 0 ? (
          <p className="text-sm text-gray-600">{t("暂无可用来源。", "No sources available.")}</p>
        ) : (
          <ol className="space-y-3">
            {sections.sources.map((source) => (
              <li key={source.id} id={`source-${source.id}`} className="scroll-mt-6 rounded-md border border-gray-200 p-3">
                <p className="text-sm">
                  <span className="mr-2 rounded bg-gray-100 px-1.5 py-0.5 font-mono text-xs">{source.id}</span>
                  <a href={source.url} target="_blank" rel="noopener noreferrer nofollow" className="break-all text-blue-700 underline hover:text-blue-900">
                    {source.title || source.url}
                  </a>
                </p>
                <p className="mt-1 text-xs text-gray-600">
                  {pick(SOURCE_TYPE_LABELS[source.source_type] ?? [source.source_type, source.source_type], lang)} ·{" "}
                  {source.platform} · {t("抓取时间：", "Fetched at: ")}
                  {formatUtc(source.fetched_at)}
                </p>
                {source.snippet && <p className="mt-2 break-words text-xs text-gray-700">{source.snippet}</p>}
              </li>
            ))}
          </ol>
        )}
      </section>
    </main>
  );
}

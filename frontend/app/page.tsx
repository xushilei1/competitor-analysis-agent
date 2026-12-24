"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import {
  createJob,
  discoverCompetitors,
  resolveProduct,
  validateCompetitor,
} from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import type {
  CompetitorCandidate,
  DisableableDimension,
  ProductInput,
} from "@/lib/api/types";

const MAX_COMPETITORS = 6;
const MAX_CUSTOM_DIMENSIONS = 3;
const MAX_EXTRA_URLS = 10;

const OPTIONAL_DIMENSIONS: { key: DisableableDimension; label: string }[] = [
  { key: "positioning", label: "定位与目标用户" },
  { key: "features", label: "核心功能与差异点" },
  { key: "reviews", label: "用户口碑" },
  { key: "social", label: "社交讨论" },
  { key: "swot", label: "各竞品优劣势" },
  { key: "opportunities", label: "差异化机会与建议" },
];

type Step = "input" | "product" | "competitors";

type CompetitorItem = CompetitorCandidate & { key: string };

function newKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;
}

function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:";
  } catch {
    return false;
  }
}

/** 只保留后端 ProductInput 契约允许的字段（候选对象还带 confidence，不能原样提交）。 */
function toProductInput(product: ProductInput): ProductInput {
  return {
    name: product.name,
    website_url: product.website_url ?? null,
    category: product.category ?? null,
    one_liner: product.one_liner ?? null,
  };
}

export default function HomePage() {
  const router = useRouter();

  const [step, setStep] = useState<Step>("input");
  const [error, setError] = useState<string | null>(null);

  // Step 1: 产品输入与识别
  const [query, setQuery] = useState("");
  const [resolving, setResolving] = useState(false);
  const [candidates, setCandidates] = useState<ProductInput[]>([]);
  const [needsDisambiguation, setNeedsDisambiguation] = useState(false);
  const [selectedIndex, setSelectedIndex] = useState<number>(-1);
  const [translatedQuery, setTranslatedQuery] = useState<string | null>(null);

  // Step 2: 竞品确认
  const [product, setProduct] = useState<ProductInput | null>(null);
  const [competitors, setCompetitors] = useState<CompetitorItem[]>([]);
  const [discovering, setDiscovering] = useState(false);
  const [manualName, setManualName] = useState("");
  const [manualUrl, setManualUrl] = useState("");
  const [validatingCompetitor, setValidatingCompetitor] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [idempotencyKey, setIdempotencyKey] = useState<string>("");

  // 报告选项（FR-016 / FR-017 / FR-018 / FR-019）
  const [language, setLanguage] = useState<"zh" | "en">("zh");
  const [languageTouched, setLanguageTouched] = useState(false);
  const [forceRefresh, setForceRefresh] = useState(false);
  const [disabledDims, setDisabledDims] = useState<Set<DisableableDimension>>(
    new Set(),
  );
  const [customDims, setCustomDims] = useState<
    { key: string; name: string; description: string; fields: string }[]
  >([]);
  const [newDimName, setNewDimName] = useState("");
  const [newDimDesc, setNewDimDesc] = useState("");
  const [newDimFields, setNewDimFields] = useState("");
  const [extraUrls, setExtraUrls] = useState<
    { key: string; scope_key: string; url: string }[]
  >([]);
  const [newExtraScope, setNewExtraScope] = useState("main");
  const [newExtraUrl, setNewExtraUrl] = useState("");

  useEffect(() => {
    if (languageTouched) return;
    const browserLang =
      typeof navigator !== "undefined" ? navigator.language.toLowerCase() : "zh";
    setLanguage(browserLang.startsWith("zh") ? "zh" : "en");
  }, [languageTouched]);

  function toggleDimension(key: DisableableDimension) {
    setDisabledDims((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  function handleAddCustomDim() {
    const name = newDimName.trim();
    const description = newDimDesc.trim();
    if (!name || !description) {
      setError("请填写自定义维度的名称与描述");
      return;
    }
    if (customDims.length >= MAX_CUSTOM_DIMENSIONS) {
      setError(`最多添加 ${MAX_CUSTOM_DIMENSIONS} 个自定义维度`);
      return;
    }
    setError(null);
    setCustomDims((prev) => [
      ...prev,
      { key: newKey(), name, description, fields: newDimFields.trim() },
    ]);
    setNewDimName("");
    setNewDimDesc("");
    setNewDimFields("");
  }

  function handleAddExtraUrl() {
    const url = newExtraUrl.trim();
    if (!isHttpUrl(url)) {
      setError("补充来源 URL 必须以 http:// 或 https:// 开头");
      return;
    }
    if (extraUrls.length >= MAX_EXTRA_URLS) {
      setError(`最多添加 ${MAX_EXTRA_URLS} 个补充来源 URL`);
      return;
    }
    setError(null);
    setExtraUrls((prev) => [
      ...prev,
      { key: newKey(), scope_key: newExtraScope, url },
    ]);
    setNewExtraUrl("");
  }

  async function handleResolve(event: FormEvent) {
    event.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) {
      setError("请输入产品名称或官网 URL");
      return;
    }
    setError(null);
    setTranslatedQuery(null);
    setResolving(true);
    try {
      const result = await resolveProduct(trimmed);
      setCandidates(result.candidates);
      setNeedsDisambiguation(result.needs_disambiguation);
      setSelectedIndex(result.needs_disambiguation ? -1 : 0);
      setTranslatedQuery(result.translated_query ?? null);
      setStep("product");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setResolving(false);
    }
  }

  async function handleConfirmProduct() {
    const chosen = candidates[selectedIndex];
    if (!chosen) return;
    const clean = toProductInput(chosen);
    setProduct(clean);
    setStep("competitors");
    setIdempotencyKey(newKey());
    await loadCompetitors(clean);
  }

  async function loadCompetitors(target: ProductInput) {
    setError(null);
    setDiscovering(true);
    try {
      const result = await discoverCompetitors(target);
      setCompetitors(
        result.candidates.map((c) => ({ ...c, key: newKey() })),
      );
    } catch (err) {
      setError(errorMessage(err));
      setCompetitors([]);
    } finally {
      setDiscovering(false);
    }
  }

  async function handleAddManual(event: FormEvent) {
    event.preventDefault();
    const name = manualName.trim();
    const url = manualUrl.trim();
    if (!name || !isHttpUrl(url)) {
      setError("请输入竞品名称与以 http:// 或 https:// 开头的官网 URL");
      return;
    }
    if (competitors.length >= MAX_COMPETITORS) {
      setError(`竞品数量上限为 ${MAX_COMPETITORS} 个`);
      return;
    }
    if (
      competitors.some(
        (c) => c.website_url.replace(/\/$/, "") === url.replace(/\/$/, ""),
      )
    ) {
      setError("该竞品已在清单中");
      return;
    }
    setError(null);
    setValidatingCompetitor(true);
    try {
      // AC-006：先校验 URL 可达且为有效页面，不通过则不加入清单
      const checked = await validateCompetitor(url);
      setCompetitors((prev) => [
        ...prev,
        {
          name,
          website_url: checked.url || url,
          reason: "手动添加",
          key: newKey(),
        },
      ]);
      setManualName("");
      setManualUrl("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setValidatingCompetitor(false);
    }
  }

  function handleRemove(key: string) {
    setCompetitors((prev) => {
      const next = prev.filter((c) => c.key !== key);
      const allowedScopes = new Set([
        "main",
        ...next.map((_, index) => `c${index + 1}`),
      ]);
      setExtraUrls((urls) => urls.filter((u) => allowedScopes.has(u.scope_key)));
      return next;
    });
  }

  async function handleStart() {
    if (!product || competitors.length === 0 || submitting) return;
    setError(null);
    setSubmitting(true);
    try {
      const key = idempotencyKey || newKey();
      if (!idempotencyKey) setIdempotencyKey(key);
      const response = await createJob(
        {
          product: toProductInput(product),
          competitors: competitors.map((c) => ({
            name: c.name,
            website_url: c.website_url,
          })),
          options: {
            language,
            force_refresh: forceRefresh,
            disabled_dimensions: Array.from(disabledDims),
            custom_dimensions: customDims.map((dim) => ({
              name: dim.name,
              description: dim.description,
              fields: dim.fields
                .split(/[,，]/)
                .map((field) => field.trim())
                .filter(Boolean),
            })),
            extra_urls: extraUrls.map((item) => ({
              scope_key: item.scope_key,
              url: item.url,
            })),
          },
        },
        key,
      );
      if (response.job_token) {
        router.push(`/jobs/${response.job_token}`);
      } else {
        setError("任务已提交，请稍候查看进度");
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="mx-auto max-w-3xl px-4 py-10">
      <header className="mb-8 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">竞品分析 Agent</h1>
          <p className="mt-2 text-gray-600">
            输入一个产品名，系统将自动识别产品、推荐竞品，并生成结构化竞品对比报告。
          </p>
        </div>
        <a
          href="/history"
          className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
        >
          本机历史
        </a>
      </header>

      {error && (
        <div
          role="alert"
          className="mb-6 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {error}
        </div>
      )}

      {step === "input" && (
        <section aria-labelledby="input-heading">
          <h2 id="input-heading" className="mb-3 text-lg font-medium">
            第 1 步：输入产品
          </h2>
          <form onSubmit={handleResolve} className="flex flex-col gap-3 sm:flex-row">
            <label htmlFor="product-query" className="sr-only">
              产品名称或官网 URL
            </label>
            <input
              id="product-query"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              maxLength={80}
              placeholder="例如：Notion、飞书 或 https://www.notion.so"
              className="flex-1 rounded-md border border-gray-300 px-3 py-2 focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
              disabled={resolving}
              autoFocus
            />
            <button
              type="submit"
              disabled={resolving}
              className="rounded-md bg-blue-600 px-5 py-2 font-medium text-white hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-60"
            >
              {resolving ? "识别中…" : "识别产品"}
            </button>
          </form>
          {resolving && (
            <p className="mt-3 text-sm text-gray-600" role="status">
              正在识别产品，通常需要几秒钟…
            </p>
          )}
        </section>
      )}

      {step === "product" && (
        <section aria-labelledby="product-heading">
          <h2 id="product-heading" className="mb-3 text-lg font-medium">
            第 2 步：确认识别结果
          </h2>
          {translatedQuery && (
            <p
              className="mb-3 rounded-md border border-blue-200 bg-blue-50 px-4 py-2 text-sm text-blue-800"
              role="status"
            >
              检测到中文输入，已转换为英文「{translatedQuery}」进行识别。
            </p>
          )}
          {needsDisambiguation ? (
            <p className="mb-3 text-sm text-gray-600">
              存在多个可能的产品，请选择你要分析的那一个：
            </p>
          ) : (
            <p className="mb-3 text-sm text-gray-600">
              已识别出以下产品，请确认：
            </p>
          )}
          <ul className="space-y-2">
            {candidates.map((candidate, index) => (
              <li key={`${candidate.website_url}-${index}`}>
                <label
                  className={`flex cursor-pointer gap-3 rounded-md border p-3 ${
                    selectedIndex === index
                      ? "border-blue-600 bg-blue-50"
                      : "border-gray-300 hover:bg-gray-50"
                  }`}
                >
                  <input
                    type="radio"
                    name="product-candidate"
                    checked={selectedIndex === index}
                    onChange={() => setSelectedIndex(index)}
                    className="mt-1"
                  />
                  <span>
                    <span className="block font-medium">{candidate.name}</span>
                    <span className="block text-sm text-gray-600">
                      {candidate.website_url}
                    </span>
                    {candidate.category && (
                      <span className="block text-sm text-gray-600">
                        类别：{candidate.category}
                      </span>
                    )}
                    {candidate.one_liner && (
                      <span className="block text-sm text-gray-600">
                        {candidate.one_liner}
                      </span>
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
          <div className="mt-5 flex gap-3">
            <button
              type="button"
              onClick={() => setStep("input")}
              className="rounded-md border border-gray-300 px-4 py-2 hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
            >
              返回修改
            </button>
            <button
              type="button"
              onClick={handleConfirmProduct}
              disabled={selectedIndex < 0}
              className="rounded-md bg-blue-600 px-5 py-2 font-medium text-white hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
            >
              确认并发现竞品
            </button>
          </div>
        </section>
      )}

      {step === "competitors" && product && (
        <section aria-labelledby="competitors-heading">
          <h2 id="competitors-heading" className="mb-3 text-lg font-medium">
            第 3 步：确认竞品
          </h2>
          <div className="mb-4 rounded-md border border-gray-200 bg-gray-50 p-3 text-sm">
            <span className="font-medium">主产品：</span>
            {product.name}
            {product.website_url ? `（${product.website_url}）` : ""}
          </div>

          {discovering ? (
            <p className="text-sm text-gray-600" role="status">
              正在推荐竞品…
            </p>
          ) : (
            <>
              <div className="mb-2 flex items-center justify-between">
                <span className="text-sm text-gray-600">
                  已选 {competitors.length} / {MAX_COMPETITORS} 个竞品
                </span>
                <button
                  type="button"
                  onClick={() => loadCompetitors(product)}
                  disabled={discovering}
                  className="text-sm text-blue-700 underline hover:text-blue-900 focus:outline-none focus:ring-2 focus:ring-blue-400"
                >
                  重新发现
                </button>
              </div>

              {competitors.length === 0 ? (
                <p className="rounded-md border border-dashed border-gray-300 p-4 text-sm text-gray-600">
                  暂无竞品，请点击“重新发现”或手动添加至少 1 个竞品。
                </p>
              ) : (
                <ul className="space-y-2">
                  {competitors.map((competitor) => (
                    <li
                      key={competitor.key}
                      className="flex items-start justify-between gap-3 rounded-md border border-gray-300 p-3"
                    >
                      <span>
                        <span className="block font-medium">{competitor.name}</span>
                        <span className="block break-all text-sm text-gray-600">
                          {competitor.website_url}
                        </span>
                        {competitor.reason && (
                          <span className="block text-sm text-gray-600">
                            {competitor.reason}
                          </span>
                        )}
                      </span>
                      <button
                        type="button"
                        onClick={() => handleRemove(competitor.key)}
                        aria-label={`删除竞品 ${competitor.name}`}
                        className="rounded-md border border-gray-300 px-3 py-1 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
                      >
                        删除
                      </button>
                    </li>
                  ))}
                </ul>
              )}

              <form
                onSubmit={handleAddManual}
                className="mt-4 grid gap-2 sm:grid-cols-[1fr_1.5fr_auto]"
              >
                <label htmlFor="manual-name" className="sr-only">
                  竞品名称
                </label>
                <input
                  id="manual-name"
                  type="text"
                  value={manualName}
                  onChange={(e) => setManualName(e.target.value)}
                  maxLength={80}
                  placeholder="竞品名称"
                  className="rounded-md border border-gray-300 px-3 py-2 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                />
                <label htmlFor="manual-url" className="sr-only">
                  竞品官网 URL
                </label>
                <input
                  id="manual-url"
                  type="url"
                  value={manualUrl}
                  onChange={(e) => setManualUrl(e.target.value)}
                  placeholder="https://competitor.com"
                  className="rounded-md border border-gray-300 px-3 py-2 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                />
                <button
                  type="submit"
                  disabled={validatingCompetitor}
                  className="rounded-md border border-gray-300 px-4 py-2 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-60"
                >
                  {validatingCompetitor ? "校验中…" : "添加竞品"}
                </button>
              </form>

              <fieldset className="mt-6 rounded-md border border-gray-200 p-4">
                <legend className="px-1 text-sm font-medium">分析选项（可选）</legend>
                <div className="grid gap-4">
                  <div className="flex flex-wrap items-center gap-4">
                    <label htmlFor="report-language" className="text-sm">
                      报告语言
                    </label>
                    <select
                      id="report-language"
                      value={language}
                      onChange={(e) => {
                        setLanguage(e.target.value as "zh" | "en");
                        setLanguageTouched(true);
                      }}
                      className="rounded-md border border-gray-300 px-2 py-1 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                    >
                      <option value="zh">中文</option>
                      <option value="en">English</option>
                    </select>
                    <label className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={forceRefresh}
                        onChange={(e) => setForceRefresh(e.target.checked)}
                      />
                      强制刷新（忽略 72 小时缓存重新采集）
                    </label>
                  </div>

                  <div>
                    <p className="mb-1 text-sm font-medium">分析维度</p>
                    <div className="flex flex-wrap gap-x-4 gap-y-1">
                      {OPTIONAL_DIMENSIONS.map((dim) => (
                        <label key={dim.key} className="flex items-center gap-1.5 text-sm">
                          <input
                            type="checkbox"
                            checked={!disabledDims.has(dim.key)}
                            onChange={() => toggleDimension(dim.key)}
                          />
                          {dim.label}
                        </label>
                      ))}
                    </div>
                  </div>

                  <div>
                    <p className="mb-1 text-sm font-medium">
                      自定义维度（最多 {MAX_CUSTOM_DIMENSIONS} 个）
                    </p>
                    {customDims.length > 0 && (
                      <ul className="mb-2 space-y-1 text-sm">
                        {customDims.map((dim) => (
                          <li
                            key={dim.key}
                            className="flex items-start justify-between gap-2 rounded border border-gray-200 px-2 py-1"
                          >
                            <span>
                              <span className="font-medium">{dim.name}</span>
                              <span className="block text-xs text-gray-600">
                                {dim.description}
                                {dim.fields ? `（字段：${dim.fields}）` : ""}
                              </span>
                            </span>
                            <button
                              type="button"
                              onClick={() =>
                                setCustomDims((prev) =>
                                  prev.filter((item) => item.key !== dim.key),
                                )
                              }
                              aria-label={`删除自定义维度 ${dim.name}`}
                              className="text-xs text-red-700 underline focus:outline-none focus:ring-2 focus:ring-blue-400"
                            >
                              删除
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                    <div className="grid gap-2 sm:grid-cols-2">
                      <input
                        type="text"
                        value={newDimName}
                        onChange={(e) => setNewDimName(e.target.value)}
                        maxLength={80}
                        placeholder="维度名称，如：是否提供公开 API"
                        aria-label="自定义维度名称"
                        className="rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                      />
                      <input
                        type="text"
                        value={newDimFields}
                        onChange={(e) => setNewDimFields(e.target.value)}
                        placeholder="期望字段（逗号分隔）"
                        aria-label="自定义维度期望字段"
                        className="rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                      />
                      <input
                        type="text"
                        value={newDimDesc}
                        onChange={(e) => setNewDimDesc(e.target.value)}
                        maxLength={500}
                        placeholder="自然语言描述：希望从已采集来源回答什么"
                        aria-label="自定义维度描述"
                        className="rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200 sm:col-span-2"
                      />
                    </div>
                    <button
                      type="button"
                      onClick={handleAddCustomDim}
                      disabled={customDims.length >= MAX_CUSTOM_DIMENSIONS}
                      className="mt-2 rounded-md border border-gray-300 px-3 py-1 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
                    >
                      添加维度
                    </button>
                  </div>

                  <div>
                    <p className="mb-1 text-sm font-medium">
                      手动补充来源（最多 {MAX_EXTRA_URLS} 个）
                    </p>
                    {extraUrls.length > 0 && (
                      <ul className="mb-2 space-y-1 text-sm">
                        {extraUrls.map((item) => (
                          <li
                            key={item.key}
                            className="flex items-start justify-between gap-2 rounded border border-gray-200 px-2 py-1"
                          >
                            <span className="break-all">
                              <span className="mr-1 rounded bg-gray-100 px-1 text-xs">
                                {item.scope_key === "main"
                                  ? product?.name || "主产品"
                                  : competitors[Number(item.scope_key.slice(1)) - 1]?.name ||
                                    item.scope_key}
                              </span>
                              {item.url}
                            </span>
                            <button
                              type="button"
                              onClick={() =>
                                setExtraUrls((prev) =>
                                  prev.filter((u) => u.key !== item.key),
                                )
                              }
                              aria-label={`删除补充来源 ${item.url}`}
                              className="text-xs text-red-700 underline focus:outline-none focus:ring-2 focus:ring-blue-400"
                            >
                              删除
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                    <div className="grid gap-2 sm:grid-cols-[130px_1fr_auto]">
                      <select
                        value={newExtraScope}
                        onChange={(e) => setNewExtraScope(e.target.value)}
                        aria-label="补充来源所属产品"
                        className="rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                      >
                        <option value="main">{product?.name || "主产品"}</option>
                        {competitors.map((competitor, index) => (
                          <option key={competitor.key} value={`c${index + 1}`}>
                            {competitor.name}
                          </option>
                        ))}
                      </select>
                      <input
                        type="url"
                        value={newExtraUrl}
                        onChange={(e) => setNewExtraUrl(e.target.value)}
                        placeholder="https://example.com/blog/announcement"
                        aria-label="补充来源 URL"
                        className="rounded-md border border-gray-300 px-2 py-1.5 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
                      />
                      <button
                        type="button"
                        onClick={handleAddExtraUrl}
                        disabled={extraUrls.length >= MAX_EXTRA_URLS}
                        className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
                      >
                        添加来源
                      </button>
                    </div>
                  </div>
                </div>
              </fieldset>

              <div className="mt-6 flex items-center gap-3">
                <button
                  type="button"
                  onClick={handleStart}
                  disabled={competitors.length === 0 || submitting}
                  className="rounded-md bg-blue-600 px-5 py-2 font-medium text-white hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-50"
                >
                  {submitting ? "正在提交…" : "开始生成"}
                </button>
                {competitors.length === 0 && (
                  <span className="text-sm text-gray-600">至少保留 1 个竞品</span>
                )}
              </div>
            </>
          )}
        </section>
      )}
    </main>
  );
}

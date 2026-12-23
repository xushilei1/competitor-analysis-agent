"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { deleteReport, getHistory, rerunReport } from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import type { HistoryReportItem } from "@/lib/api/types";
import {
  clearManageToken,
  getManageToken,
  newIdempotencyKey,
} from "@/lib/manage";

function formatUtc(value: string | null): string {
  if (!value) return "—";
  const hasZone = /(Z|[+-]\d{2}:?\d{2})$/.test(value);
  const date = new Date(hasZone ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return value;
  return `${date.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

export default function HistoryPage() {
  const router = useRouter();
  const [reports, setReports] = useState<HistoryReportItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await getHistory();
      setReports(data.reports);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const filtered = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    if (!keyword) return reports;
    return reports.filter((item) => {
      const haystack = [
        item.product_name,
        item.title,
        ...item.competitor_names,
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(keyword);
    });
  }, [reports, query]);

  async function handleRerun(item: HistoryReportItem) {
    const manageToken = getManageToken(item.report_id);
    if (!manageToken || busyId) return;
    setBusyId(item.report_id);
    setActionError(null);
    try {
      const response = await rerunReport(
        item.access_token,
        manageToken,
        newIdempotencyKey(),
      );
      if (response.job_token) {
        router.push(`/jobs/${response.job_token}`);
      } else {
        setActionError("任务已提交，请稍候在任务页查看");
      }
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(item: HistoryReportItem) {
    const manageToken = getManageToken(item.report_id);
    if (!manageToken || busyId) return;
    setBusyId(item.report_id);
    setActionError(null);
    try {
      await deleteReport(item.access_token, manageToken);
      clearManageToken(item.report_id);
      setConfirmDeleteId(null);
      setReports((prev) => prev.filter((r) => r.report_id !== item.report_id));
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setBusyId(null);
    }
  }

  return (
    <main className="mx-auto max-w-3xl px-4 py-10">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">本机历史</h1>
          <p className="mt-1 text-sm text-gray-600">
            当前浏览器创建的竞品分析报告
          </p>
        </div>
        <a
          href="/"
          className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
        >
          + 新建分析
        </a>
      </header>

      <div className="mb-4">
        <label htmlFor="history-search" className="sr-only">
          按产品名或竞品名检索
        </label>
        <input
          id="history-search"
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="按产品名或竞品名检索"
          className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:border-blue-600 focus:outline-none focus:ring-2 focus:ring-blue-200"
        />
      </div>

      {actionError && (
        <div
          role="alert"
          className="mb-4 rounded-md border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {actionError}
        </div>
      )}

      {loading ? (
        <div aria-busy="true" className="space-y-3">
          <div className="h-20 w-full animate-pulse rounded bg-gray-200" />
          <div className="h-20 w-full animate-pulse rounded bg-gray-200" />
          <p className="text-sm text-gray-600" role="status">
            正在加载本机历史…
          </p>
        </div>
      ) : error ? (
        <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-4 text-red-800">
          <p>{error}</p>
          <button
            type="button"
            onClick={() => void load()}
            className="mt-3 rounded-md border border-red-400 px-4 py-1.5 text-sm hover:bg-red-100 focus:outline-none focus:ring-2 focus:ring-red-400"
          >
            重试
          </button>
        </div>
      ) : reports.length === 0 ? (
        <div className="rounded-md border border-dashed border-gray-300 p-6 text-sm text-gray-600">
          <p>当前浏览器还没有生成过报告。</p>
          <p className="mt-2">
            本机历史仅保存在当前浏览器中；清除浏览器数据或更换设备后此列表不再显示旧报告，但已保存的报告链接在有效期内仍可访问。
          </p>
        </div>
      ) : filtered.length === 0 ? (
        <p className="rounded-md border border-dashed border-gray-300 p-4 text-sm text-gray-600">
          没有匹配“{query}”的报告。
        </p>
      ) : (
        <ul className="space-y-3">
          {filtered.map((item) => {
            const hasManage = Boolean(getManageToken(item.report_id));
            const busy = busyId === item.report_id;
            return (
              <li key={item.report_id} className="rounded-md border border-gray-200 p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <h2 className="font-medium">
                      <a
                        href={`/r/${item.access_token}`}
                        className="text-blue-800 underline hover:text-blue-900 focus:outline-none focus:ring-2 focus:ring-blue-400"
                      >
                        {item.title}
                      </a>
                    </h2>
                    <p className="mt-1 text-sm text-gray-600">
                      生成时间：{formatUtc(item.created_at)} · 有效期至：{formatUtc(item.expires_at)}
                    </p>
                    {item.competitor_names.length > 0 && (
                      <p className="mt-1 text-sm text-gray-600">
                        竞品：{item.competitor_names.join("、")}
                      </p>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {hasManage ? (
                      <>
                        <button
                          type="button"
                          onClick={() => void handleRerun(item)}
                          disabled={busy}
                          className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-60"
                        >
                          {busy ? "处理中…" : "重新生成"}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(item.report_id)}
                          disabled={busy}
                          className="rounded-md border border-red-300 px-3 py-1.5 text-sm text-red-700 hover:bg-red-50 focus:outline-none focus:ring-2 focus:ring-red-400 disabled:opacity-60"
                        >
                          删除
                        </button>
                      </>
                    ) : (
                      <span className="text-xs text-gray-500">
                        仅可查看（管理凭证不在本浏览器）
                      </span>
                    )}
                  </div>
                </div>

                {confirmDeleteId === item.report_id && (
                  <div
                    role="dialog"
                    aria-modal="true"
                    aria-label="确认删除报告"
                    className="mt-3 rounded-md border border-red-300 bg-red-50 p-3"
                  >
                    <p className="text-sm text-red-900">
                      删除后报告链接立即失效且无法恢复，确定删除《{item.title}》吗？
                    </p>
                    <div className="mt-2 flex gap-2">
                      <button
                        type="button"
                        autoFocus
                        onClick={() => setConfirmDeleteId(null)}
                        className="rounded-md border border-gray-300 bg-white px-3 py-1.5 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400"
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleDelete(item)}
                        disabled={busy}
                        className="rounded-md bg-red-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-red-700 focus:outline-none focus:ring-2 focus:ring-red-400 disabled:opacity-60"
                      >
                        {busy ? "正在删除…" : "确认删除"}
                      </button>
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </main>
  );
}

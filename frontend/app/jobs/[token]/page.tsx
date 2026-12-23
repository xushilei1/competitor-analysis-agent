"use client";

import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { cancelJob, getJob, jobEventsUrl } from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import type { JobStatus } from "@/lib/api/types";
import { saveManageToken } from "@/lib/manage";

const STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  succeeded: "已完成",
  partial_success: "部分成功",
  failed: "失败",
  cancelled: "已取消",
};

const STAGE_LABELS: Record<string, string> = {
  queued: "排队中",
  collect: "采集官网与定价页",
  extract: "抽取定价信息",
  synthesize: "生成报告内容",
  persist: "保存报告",
};

const SOURCE_LABELS: Record<string, string> = {
  official: "官网",
  pricing: "定价页",
  reviews: "用户评论",
  social: "社交媒体",
};

const UNIT_STATUS_LABELS: Record<string, string> = {
  ok: "成功",
  partial: "部分成功",
  no_data: "无数据",
  unavailable: "不可用",
};

const UNIT_STATUS_STYLES: Record<string, string> = {
  ok: "bg-green-100 text-green-800",
  partial: "bg-yellow-100 text-yellow-800",
  no_data: "bg-gray-100 text-gray-700",
  unavailable: "bg-red-100 text-red-800",
};

const TERMINAL = new Set(["succeeded", "partial_success", "failed", "cancelled"]);
const SUCCESS = new Set(["succeeded", "partial_success"]);

function competitorLabel(key: string): string {
  if (key === "main") return "主产品";
  const match = /^c(\d+)$/.exec(key);
  return match ? `竞品 ${match[1]}` : key;
}

function formatElapsed(startedAt: string | null, endedAt: string | null): string {
  if (!startedAt) return "00:00";
  const start = new Date(startedAt).getTime();
  const end = endedAt ? new Date(endedAt).getTime() : Date.now();
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  const minutes = Math.floor(seconds / 60);
  return `${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

export default function JobPage() {
  const params = useParams<{ token: string }>();
  const token = String(params.token);
  const router = useRouter();

  const [job, setJob] = useState<JobStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [now, setNow] = useState<number>(() => Date.now());

  const refresh = useCallback(async () => {
    try {
      const latest = await getJob(token);
      setJob(latest);
      setError(null);
      if (latest.report_access_token && latest.report_id && latest.manage_token) {
        // 管理凭证只在本浏览器保存一次（仅创建浏览器持有）
        saveManageToken(latest.report_id, latest.manage_token);
      }
      if (latest.report_access_token && SUCCESS.has(latest.status)) {
        router.replace(`/r/${latest.report_access_token}`);
      }
    } catch (err) {
      setError(errorMessage(err));
    }
  }, [token, router]);

  useEffect(() => {
    void refresh();
    const pollTimer = window.setInterval(() => void refresh(), 2000);
    const clockTimer = window.setInterval(() => setNow(Date.now()), 1000);

    const source = new EventSource(jobEventsUrl(token));
    const handleEvent = () => void refresh();
    for (const name of ["progress", "stage", "done", "error"]) {
      source.addEventListener(name, handleEvent);
    }

    return () => {
      window.clearInterval(pollTimer);
      window.clearInterval(clockTimer);
      source.close();
    };
  }, [token, refresh]);

  async function handleCancel() {
    if (cancelling) return;
    setCancelling(true);
    try {
      await cancelJob(token);
      await refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setCancelling(false);
    }
  }

  if (!job && error) {
    return (
      <main className="mx-auto max-w-2xl px-4 py-10">
        <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-4 text-red-800">
          <p>{error}</p>
          <button
            type="button"
            onClick={() => void refresh()}
            className="mt-3 rounded-md border border-red-400 px-4 py-1.5 text-sm hover:bg-red-100 focus:outline-none focus:ring-2 focus:ring-red-400"
          >
            重试
          </button>
        </div>
      </main>
    );
  }

  if (!job) {
    return (
      <main className="mx-auto max-w-2xl px-4 py-10" aria-busy="true">
        <div className="h-6 w-40 animate-pulse rounded bg-gray-200" />
        <div className="mt-4 h-3 w-full animate-pulse rounded bg-gray-200" />
        <p className="mt-4 text-sm text-gray-600" role="status">
          正在加载任务状态…
        </p>
      </main>
    );
  }

  const isTerminal = TERMINAL.has(job.status);
  const elapsedSource = job.started_at ?? job.created_at;
  const elapsed = formatElapsed(elapsedSource, job.finished_at);
  const percent = Math.min(100, Math.max(0, job.progress.percent));

  return (
    <main className="mx-auto max-w-2xl px-4 py-10">
      <header className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">报告生成任务</h1>
          <p className="mt-1 text-sm text-gray-600">
            状态：
            <span
              className={`ml-1 rounded-full px-2 py-0.5 text-xs font-medium ${
                job.status === "failed" || job.status === "cancelled"
                  ? "bg-red-100 text-red-800"
                  : SUCCESS.has(job.status)
                    ? "bg-green-100 text-green-800"
                    : "bg-blue-100 text-blue-800"
              }`}
              aria-live="polite"
            >
              {STATUS_LABELS[job.status] ?? job.status}
            </span>
          </p>
        </div>
        <div className="text-sm text-gray-600" aria-live="off">
          已耗时 <span className="font-mono">{elapsed}</span>
        </div>
      </header>

      <section aria-labelledby="progress-heading" className="rounded-md border border-gray-200 p-4">
        <h2 id="progress-heading" className="mb-2 text-base font-medium">
          {job.stage ? (STAGE_LABELS[job.stage] ?? job.stage) : "准备中"}
        </h2>
        <div
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(percent)}
          aria-label="任务进度"
          className="h-3 w-full overflow-hidden rounded-full bg-gray-200"
        >
          <div
            className="h-full rounded-full bg-blue-600 transition-all"
            style={{ width: `${percent}%` }}
          />
        </div>
        <p className="mt-2 text-sm text-gray-600" aria-live="polite">
          已完成 {job.progress.completed_units} / {job.progress.total_units} 个采集单元（
          {Math.round(percent)}%）
        </p>

        {job.progress.units.length > 0 && (
          <ul className="mt-4 space-y-2">
            {job.progress.units.map((unit) => (
              <li
                key={`${unit.competitor_key}-${unit.source_type}`}
                className="flex items-center justify-between rounded-md border border-gray-200 px-3 py-2 text-sm"
              >
                <span>
                  {competitorLabel(unit.competitor_key)} ·{" "}
                  {SOURCE_LABELS[unit.source_type] ?? unit.source_type}
                </span>
                <span
                  className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                    UNIT_STATUS_STYLES[unit.status] ?? "bg-gray-100 text-gray-700"
                  }`}
                >
                  {UNIT_STATUS_LABELS[unit.status] ?? unit.status}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {job.error && (
        <section
          role="alert"
          className="mt-4 rounded-md border border-red-300 bg-red-50 p-4 text-sm text-red-800"
        >
          <p className="font-medium">
            任务{STATUS_LABELS[job.status] ?? "失败"}
            {job.error.stage ? `（阶段：${STAGE_LABELS[job.error.stage] ?? job.error.stage}）` : ""}
          </p>
          <p className="mt-1">{job.error.message}</p>
          {job.status === "failed" && (
            <ul className="mt-2 list-disc pl-5">
              <li>可返回首页重新提交任务（重试）</li>
              <li>减少竞品数量后再试</li>
              <li>或稍后再试</li>
            </ul>
          )}
        </section>
      )}

      {!isTerminal && (
        <div className="mt-5">
          <button
            type="button"
            onClick={handleCancel}
            disabled={cancelling}
            className="rounded-md border border-gray-300 px-4 py-2 text-sm hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-400 disabled:opacity-60"
          >
            {cancelling ? "正在取消…" : "取消任务"}
          </button>
        </div>
      )}

      {job.report_access_token && SUCCESS.has(job.status) && (
        <p className="mt-5 text-sm">
          <a
            href={`/r/${job.report_access_token}`}
            className="text-blue-700 underline hover:text-blue-900"
          >
            查看报告 →
          </a>
        </p>
      )}

      {error && job && (
        <p role="alert" className="mt-4 text-sm text-red-700">
          {error}
        </p>
      )}

      <p className="mt-6 text-xs text-gray-500">
        刷新或关闭后重新打开本页面仍可查看当前进度；完成后将自动跳转到报告页。
      </p>
    </main>
  );
}

/**
 * 报告管理凭证（manage token）的浏览器本地存储（设计文档 §12.2）。
 * 键：`ca:manage:{report_id}`。清除浏览器数据后管理能力消失，仅保留只读访问。
 */

const PREFIX = "ca:manage:";

export function saveManageToken(reportId: string, manageToken: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(`${PREFIX}${reportId}`, manageToken);
  } catch {
    // 隐私模式或存储已满时忽略：仅失去管理能力，不影响报告只读访问
  }
}

export function getManageToken(reportId: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(`${PREFIX}${reportId}`);
  } catch {
    return null;
  }
}

export function clearManageToken(reportId: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(`${PREFIX}${reportId}`);
  } catch {
    // ignore
  }
}

export function newIdempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;
}

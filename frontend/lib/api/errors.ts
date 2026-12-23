import { ApiError } from "./client";

/** 错误码 → 面向用户的兜底文案（后端已返回中文 message，优先使用）。 */
const FALLBACK_MESSAGES: Record<string, string> = {
  ERR_PRODUCT_NOT_IDENTIFIED: "未能识别该产品，请检查名称拼写或补充官网 URL",
  ERR_PRODUCT_AMBIGUOUS: "存在多个同名产品，请从候选中选择",
  ERR_INVALID_COMPETITOR: "竞品信息无效，请检查名称与官网 URL",
  ERR_INSUFFICIENT_COMPETITORS: "至少保留 1 个竞品",
  ERR_UPSTREAM_UNAVAILABLE: "服务暂时不可用，请稍后重试",
  ERR_NETWORK: "无法连接服务，请检查网络后重试",
  ERR_REPORT_NOT_FOUND: "报告不存在或链接无效",
  ERR_SHARE_LINK_EXPIRED: "报告链接已失效或已过期",
  ERR_VALIDATION_FAILED: "输入内容不符合要求，请检查后重试",
};

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message || FALLBACK_MESSAGES[error.code] || "请求失败，请稍后重试";
  }
  return "发生未知错误，请稍后重试";
}

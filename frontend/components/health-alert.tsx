import Link from "next/link";
import type { HealthStatus } from "@/lib/api/data-health";
import { AlertIcon } from "./icons";

/**
 * A small warning in the header, only when the data health verdict is 異常. 正常 and 留意 show
 * nothing here (the 資料健康狀態 page has the details), so the header stays quiet.
 */
export function HealthAlert({ status }: { status: HealthStatus | null }) {
  if (status === null || status.overall !== "alert") return null;
  return (
    <Link
      href="/data-health"
      className="health-alert"
      title={status.summary}
      aria-label={`資料異常：${status.summary}`}
    >
      <AlertIcon size={16} />
      <span className="health-alert-label">資料異常</span>
    </Link>
  );
}

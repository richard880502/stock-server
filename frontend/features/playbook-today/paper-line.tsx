"use client";

import Link from "next/link";
import { PAPER_RECORD_ID } from "@/features/playbook-page/paper-record";
import { usePlaybookResource } from "@/features/playbook/use-playbook";
import { getPlaybookPaper, type PlaybookPaper } from "@/lib/api/playbook-paper";

/** One line in the 成績 block, only once there are site accounts to look at. */
export function PaperLineView({ data }: { data: PlaybookPaper | null }) {
  if (!data?.enabled || data.accounts.length === 0) return null;
  return (
    <Link href={`/playbook?tab=record#${PAPER_RECORD_ID}`} className="today-more">
      看規則照做的模擬帳戶實績 →
    </Link>
  );
}

const loadPaper = (_key: string, signal: AbortSignal) => getPlaybookPaper({ signal });

/** A failure shows nothing: the line is a pointer, not content. */
export function PaperLine() {
  const { data } = usePlaybookResource("paper", loadPaper);
  return <PaperLineView data={data} />;
}

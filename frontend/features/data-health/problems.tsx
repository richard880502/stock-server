import { AlertIcon, CheckIcon } from "@/components/icons";
import type { HealthProblem, HealthReport } from "@/lib/api/data-health";
import { LEVEL_LABEL, formatMoment } from "./format";

/** The verdict and what is wrong right now, above everything else. */
export function ProblemList({ report }: { report: HealthReport }) {
  const Icon = report.overall === "ok" ? CheckIcon : AlertIcon;
  return (
    <div className="dh-verdict" data-level={report.overall}>
      <div className="dh-verdict-head">
        <span className="dh-verdict-badge" data-level={report.overall}>
          <Icon size={16} />
          {LEVEL_LABEL[report.overall]}
        </span>
        <p>{report.summary}</p>
        <span className="note">更新於 {formatMoment(report.as_of)}</span>
      </div>
      {report.problems.length > 0 && (
        <ul className="dh-problems" aria-label="目前的問題">
          {report.problems.map((problem) => (
            <ProblemItem key={problem.key} problem={problem} />
          ))}
        </ul>
      )}
    </div>
  );
}

function ProblemItem({ problem }: { problem: HealthProblem }) {
  return (
    <li data-level={problem.level}>
      <span className="dh-level" data-level={problem.level}>
        {LEVEL_LABEL[problem.level]}
      </span>
      <span className="dh-problem-text">{problem.message}</span>
      {problem.missed > 0 && <span className="dh-problem-meta">已漏 {problem.missed} 個</span>}
    </li>
  );
}

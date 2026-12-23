import { describe, expect, it } from "vitest";

import { DEBATE_DONE, VERDICTS } from "./fixtures";

describe("playbook fixtures", () => {
  it("cover every status, the computing state, an ETF and the three holding states", () => {
    const all = Object.values(VERDICTS);
    expect(new Set(all.map((v) => v.status))).toEqual(
      new Set(["enter", "wait", "avoid", "not_listed", "insufficient"]),
    );
    expect(VERDICTS.computing.odds_state).toBe("computing");
    expect(VERDICTS.etf.odds_state).toBe("unavailable");
    expect(new Set(all.flatMap((v) => (v.holding ? [v.holding.status] : [])))).toEqual(
      new Set(["hold", "watch", "exit"]),
    );
  });

  it("only let a stock be entered with ready odds graded enough", () => {
    for (const verdict of Object.values(VERDICTS).filter((v) => v.status === "enter")) {
      expect(verdict.odds_state).toBe("ready");
      expect(verdict.evidence_grade).toBe("enough");
      expect(verdict.odds).not.toBeNull();
    }
  });

  it("refer only to facts the debate carries", () => {
    const result = DEBATE_DONE.result!;
    const known = new Set(result.facts.map((fact) => fact.id));
    const parts = [result.bull, result.bear].flatMap((side) => side.claims.flatMap((c) => c.parts));
    for (const part of parts) {
      if (part.fact_id) expect(known).toContain(part.fact_id);
    }
  });
});

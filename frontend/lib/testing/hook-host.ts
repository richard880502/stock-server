// Test-only: runs a hook or a component function with working state, refs and effects but no DOM
// (the unit tests run in plain node). Use it with
//   vi.mock("react", async (original) => ({ ...(await original()), ...(await import("@/lib/testing/hook-host")).hooks }));
type Deps = readonly unknown[] | undefined;
type Effect = () => void | (() => void);
type Slot = { value?: unknown; deps?: Deps; cleanup?: void | (() => void) };

const changed = (before: Deps, after: Deps) =>
  !before || !after || before.length !== after.length || before.some((item, i) => !Object.is(item, after[i]));

let active: { slot: () => Slot; queue: (slot: Slot, run: Effect) => void; dirty: () => void } | null = null;
const host = () => {
  if (!active) throw new Error("hook used outside mountHook()");
  return active;
};

function memo<T>(make: () => T, deps: Deps): T {
  const slot = host().slot();
  if (!("value" in slot) || changed(slot.deps, deps)) {
    slot.value = make();
    slot.deps = deps;
  }
  return slot.value as T;
}

/** Replacements for the React hooks of the same names. */
export const hooks = {
  useState<T>(initial?: T | (() => T)) {
    const { slot: next, dirty } = host();
    const slot = next();
    if (!("value" in slot)) slot.value = typeof initial === "function" ? (initial as () => T)() : initial;
    const set = (update: T | ((current: T) => T)) => {
      const value = typeof update === "function" ? (update as (current: T) => T)(slot.value as T) : update;
      if (Object.is(value, slot.value)) return;
      slot.value = value;
      dirty();
    };
    return [slot.value as T, set] as const;
  },
  useRef: <T>(initial: T) => memo(() => ({ current: initial }), []),
  useMemo: memo,
  useCallback: <T>(fn: T, deps: Deps) => memo(() => fn, deps),
  useEffect(run: Effect, deps?: Deps) {
    const { slot: next, queue } = host();
    const slot = next();
    if (!("deps" in slot) || changed(slot.deps, deps)) {
      slot.deps = deps;
      queue(slot, run);
    }
  },
};

/** Mounts `render` and re-renders it on every state change; `current` is its latest return value. */
export function mountHook<T>(render: () => T) {
  const slots: Slot[] = [];
  let busy = false;
  let again = false;
  const mounted = { current: undefined as T, unmount: () => slots.forEach((slot) => slot.cleanup?.()) };
  const update = () => {
    again = true;
    if (busy) return;
    busy = true;
    try {
      for (let round = 0; again; round += 1) {
        if (round > 50) throw new Error("too many re-renders");
        again = false;
        let index = 0;
        const effects: [Slot, Effect][] = [];
        active = {
          slot: () => (slots[index++] ??= {}),
          queue: (slot, run) => effects.push([slot, run]),
          dirty: update,
        };
        try {
          mounted.current = render();
        } finally {
          active = null;
        }
        for (const [slot, run] of effects) {
          slot.cleanup?.();
          slot.cleanup = run();
        }
      }
    } finally {
      busy = false;
    }
  };
  update();
  return mounted;
}

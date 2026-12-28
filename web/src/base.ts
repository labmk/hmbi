// The mount prefix HMC may serve this app under (hmkit contract/spec.md §2,
// docs/architecture.md, "Mounting"). This literal is a BUILD-TIME placeholder —
// Vite's `base` (vite.config.ts) writes it into every asset URL it emits,
// and the server (hmbi/mount.py `served_bytes`) substitutes it for the real
// value in every served .js/.css/.html/.webmanifest — "" standalone,
// "/hmbi" mounted. One build serves both.
//
// NEVER read the mount base from anywhere else at runtime (no querying
// `window.location`, no environment): a cached bundle would keep
// yesterday's mount after a re-enroll, since the substitution happens once,
// server-side, per file — not per request.
//
// Always concatenate, never interpolate a NEW literal next to this one
// (`BASE + "/api/x"`, not `` `${BASE}x` `` glued onto a second `/__HMBI_BASE__`)
// — `hmkit/tools/mount-check` greps the shipped JS for exactly that shape.
export const BASE = "/__HMBI_BASE__";

// The install's name (contract 2.23 §2 rule 8), substituted by the same `served_bytes`: "hmbi"
// standalone and at /hmbi, "hmbi2" at /hmbi2. Browser storage, caches and the CSRF header carry
// it, so two installs on one origin never read each other's keys.
export const NAME = "__HMBI_NAME__";

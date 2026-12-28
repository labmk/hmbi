import { createRouter, createWebHistory } from "vue-router";
import CalendarView from "../views/CalendarView.vue";
import NoAccessView from "../views/NoAccessView.vue";
import AccountView from "../views/AccountView.vue";
import EventFormView from "../views/EventFormView.vue";
import TaskFormView from "../views/TaskFormView.vue";
import TasksView from "../views/TasksView.vue";
import WallView from "../views/WallView.vue";
import AboutView from "../views/AboutView.vue";
import ReviewView from "../views/ReviewView.vue";
import { isSignedIn, probeSession, hmcLoginUrl } from "../session";
import { BASE } from "../base";
import { place } from "../place";

const router = createRouter({
  // BASE + "/" (docs/architecture.md, "Mounting"): "/" standalone, unchanged.
  // Every route below stays a plain "/account" etc — vue-router resolves
  // them against this history base, so they need no BASE of their own.
  history: createWebHistory(BASE + "/"),
  routes: [
    // Signed in to HMC, no entry for hmbi: nothing to sign in to, so a page that says so.
    { path: "/no-access", name: "no-access", component: NoAccessView, meta: { public: true } },
    { path: "/", name: "calendar", component: CalendarView, meta: {} },
    { path: "/account", name: "account", component: AccountView, meta: { back: "from", backLabel: "nav.calendar" } },
    // Settings became Account (hmbi 3.03.0, one account menu of four): old links and bookmarks
    // keep working.
    { path: "/settings", redirect: "/account" },
    { path: "/review", name: "review", component: ReviewView, meta: {} },
    { path: "/tasks", name: "tasks", component: TasksView, meta: {} },
    { path: "/events/new", name: "event-create", component: EventFormView, meta: { back: "from", backLabel: "nav.calendar" } },
    { path: "/events/:id/edit", name: "event-edit", component: EventFormView, meta: { back: "from", backLabel: "nav.calendar" } },
    { path: "/tasks/new", name: "task-create", component: TaskFormView, meta: { back: "from", backLabel: "nav.calendar" } },
    { path: "/tasks/:id/edit", name: "task-edit", component: TaskFormView, meta: { back: "from", backLabel: "nav.calendar" } },
    { path: "/wall/:view(calendar|timeline|school|reminders)", name: "wall", component: WallView, meta: { public: true } },
    // Public: "what is this and which version" needs no account (webapp.md §7c).
    { path: "/about", name: "about", component: AboutView, meta: { public: true } },
  ],
});

// Back below a section leads to the section it was opened from (place.ts).
router.afterEach((to) => {
  if (to.name === "calendar" || to.name === "tasks" || to.name === "review") place.section = to.name;
});

router.beforeEach(async (to, _from, next) => {
  const isPublic = to.matched.some((r) => r.meta.public);
  // No local flag is not "signed out": HMC's sign-in leaves only the hm_access cookie, which the
  // server can see and this code cannot. Signed out is HMC's page, not this app's: the person
  // comes back to the route they asked for (hmbi#109).
  if (!isPublic && !isSignedIn()) {
    const probe = await probeSession();
    if (probe === "forbidden") {
      next({ name: "no-access" });
      return;
    }
    if (probe !== "ok") {
      // "regrant" and "none" both go through HMC's sign-in: a fresh token, then this route again.
      location.assign(hmcLoginUrl(BASE + to.fullPath));
      next(false);
      return;
    }
  }
  next();
});

export default router;

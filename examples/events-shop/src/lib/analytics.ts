import posthog from "posthog-js";

// A capture in a shared module that no route owns: Rhumb reports
// `event_unlinked`, never a journey it cannot prove.
posthog.capture("app_started");

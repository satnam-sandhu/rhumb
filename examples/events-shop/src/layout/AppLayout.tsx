import posthog from "posthog-js";

export default function AppLayout() {
  // In a layout file, so this links to every route that uses the layout.
  posthog.capture("layout_viewed");
  return <div />;
}

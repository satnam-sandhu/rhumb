import posthog from "posthog-js";

export default function Orders({ orderName }: { orderName: string }) {
  // Dynamic name: reported as `event_dynamic_name`, never guessed.
  posthog.capture(orderName);
  return <div>orders</div>;
}

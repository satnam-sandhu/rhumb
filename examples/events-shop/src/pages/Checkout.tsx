import { logEvent } from "firebase/analytics";
import posthog from "posthog-js";

import { EVENTS as E } from "../lib/barrel";

export default function Checkout() {
  // Barrel alias + object property, then the two-argument Firebase form.
  posthog.capture(E.PAYMENT_COMPLETED);
  logEvent(analytics, "purchase_completed");
  return <div>done</div>;
}

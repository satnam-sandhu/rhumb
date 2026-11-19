import posthog from "posthog-js";
import { Link } from "react-router";

import { EVENTS } from "../lib/events";

export default function Cart() {
  // Imported object property.
  posthog.capture(EVENTS.CART_VIEWED);
  return (
    <div>
      <Link to="/">Home</Link>
      <Link to="/checkout">Checkout</Link>
    </div>
  );
}

import { track } from "@segment/analytics-next";
import { Link } from "react-router";

import { CART_CTA } from "../lib/events";

export default function Home() {
  // Named Segment import + imported constant.
  track(CART_CTA);
  return <Link to="/cart">Cart</Link>;
}

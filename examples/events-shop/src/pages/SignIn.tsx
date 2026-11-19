import posthog from "posthog-js";

export default function SignIn() {
  posthog.capture("signin_viewed");
  return <div>signin</div>;
}

import { useSearchParams } from "react-router";

const REASONS: Record<string, string> = {
  login_failed: "Sign-in failed or took too long. Please try again.",
  email_not_verified: "Your account needs a verified email address before you can sign in.",
  identity_conflict: "This email address already belongs to another account. Contact an administrator.",
  account_disabled: "Your account is disabled. Contact an administrator.",
  identity_unavailable: "The sign-in service is unavailable. Try again in a few minutes.",
};

export function Login() {
  const [params] = useSearchParams();
  const error = params.get("error");
  return (
    <main className="mx-auto max-w-md px-6 pt-[18vh]">
      <h1 className="mb-2">Developer Platform</h1>
      <p className="text-muted mb-8">Register, deploy and watch over your team’s services.</p>
      {error && (
        <p role="alert" className="border-bad text-bad mb-6 border-l-4 py-1 pl-3">
          {REASONS[error] ?? REASONS.login_failed}
        </p>
      )}
      <a href="/api/v1/auth/login" className="button primary">Sign in</a>
    </main>
  );
}

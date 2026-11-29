import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { AlertCircle, ArrowRight } from "lucide-react";

import { AuthLayout } from "@/components/auth/AuthLayout";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useRegister } from "@/hooks/useAuth";

export function RegisterPage() {
  const navigate = useNavigate();
  const registerMutation = useRegister();

  const [fullName, setFullName] = useState("");
  const [organizationName, setOrganizationName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setValidationError(null);

    const trimmedName = fullName.trim();
    const trimmedEmail = email.trim();
    const trimmedOrg = organizationName.trim();

    if (!trimmedName || !trimmedEmail) {
      setValidationError("Full name and email address are required.");
      return;
    }
    if (password.length < 8) {
      setValidationError("Password must be at least 8 characters long.");
      return;
    }

    try {
      await registerMutation.mutateAsync({
        full_name: trimmedName,
        email: trimmedEmail,
        password,
        organization_name: trimmedOrg || undefined,
      });
      navigate("/", { replace: true });
    } catch {
      // Error surfaced via registerMutation.error
    }
  }

  const activeError = validationError ?? registerMutation.error?.message ?? null;

  return (
    <AuthLayout>
      <Card>
        <CardHeader>
          <CardTitle className="text-lg">Create your OpsPilot account</CardTitle>
          <CardDescription>
            Creates your user account and default owner organization workspace.
          </CardDescription>
        </CardHeader>

        <form onSubmit={handleSubmit} noValidate>
          <CardContent className="space-y-4">
            {activeError && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-md border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
              >
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
                <span>{activeError}</span>
              </div>
            )}

            <div className="space-y-1.5">
              <label
                htmlFor="register-full-name"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Full name
              </label>
              <Input
                id="register-full-name"
                type="text"
                autoComplete="name"
                placeholder="Alex Rivera"
                value={fullName}
                onChange={(event) => setFullName(event.target.value)}
                required
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="register-organization"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Organization / workspace name{" "}
                <span className="text-[var(--text-muted)]">(optional)</span>
              </label>
              <Input
                id="register-organization"
                type="text"
                autoComplete="organization"
                placeholder="Acme Engineering"
                value={organizationName}
                onChange={(event) => setOrganizationName(event.target.value)}
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="register-email"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Email address
              </label>
              <Input
                id="register-email"
                type="email"
                autoComplete="email"
                placeholder="alex@company.dev"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                required
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="register-password"
                className="text-xs font-medium text-[var(--text-secondary)]"
              >
                Password
              </label>
              <Input
                id="register-password"
                type="password"
                autoComplete="new-password"
                placeholder="Minimum 8 characters"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                required
              />
            </div>

            <Button
              type="submit"
              className="w-full"
              disabled={registerMutation.isPending}
            >
              {registerMutation.isPending ? "Creating workspace..." : "Create account"}
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Button>
          </CardContent>
        </form>

        <CardFooter className="justify-between">
          <span>Already have an account?</span>
          <Link
            to="/login"
            className="font-medium text-sky-400 hover:text-sky-300 focus-visible:outline-none focus-visible:underline"
          >
            Sign in
          </Link>
        </CardFooter>
      </Card>
    </AuthLayout>
  );
}

"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Button, ErrorBanner, Input } from "@vlsi-studio/ui";
import { apiClient } from "@/lib/api";

export default function RegisterPage() {
  const router = useRouter();
  const [fullName, setFullName] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [submitting, setSubmitting] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      await apiClient.register({
        full_name: fullName.trim(),
        email: email.trim(),
        password,
      });
      router.replace("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Registration failed");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#090b10] p-4">
      <div className="w-full max-w-sm rounded-[6px] border border-[#1e2430] bg-[#0f131a] p-6">
        <div className="mb-6 flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-[4px] border border-[#3b82f6]/50 bg-[#172554]/60 font-mono text-xs font-bold text-[#93c5fd]">
            VS
          </div>
          <div>
            <h1 className="text-sm font-semibold text-[#f1f5f9]">Create VLSI Studio Account</h1>
            <p className="font-mono text-[10px] text-[#64748b]">PROVISIONS DEFAULT WORKSPACE</p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-3.5">
          {error ? <ErrorBanner message={error} /> : null}
          <div>
            <label
              htmlFor="full_name"
              className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]"
            >
              Full Name
            </label>
            <Input
              id="full_name"
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              placeholder="Ada Lovelace"
              autoComplete="name"
              required
              minLength={2}
            />
          </div>
          <div>
            <label
              htmlFor="email"
              className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]"
            >
              Work Email
            </label>
            <Input
              id="email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="ada@example.com"
              autoComplete="email"
              required
            />
          </div>
          <div>
            <label
              htmlFor="password"
              className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]"
            >
              Password (min 10 chars)
            </label>
            <Input
              id="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="At least 10 characters"
              autoComplete="new-password"
              required
              minLength={10}
            />
          </div>
          <Button type="submit" size="lg" className="w-full" loading={submitting}>
            Create Workspace
          </Button>
        </form>

        <div className="mt-4 border-t border-[#1e2430] pt-3 text-center text-xs text-[#94a3b8]">
          Already registered?{" "}
          <Link href="/login" className="text-[#60a5fa] hover:underline">
            Sign in
          </Link>
        </div>
      </div>
    </div>
  );
}

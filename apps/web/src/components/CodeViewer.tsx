"use client";

import dynamic from "next/dynamic";
import { LoadingState } from "@vlsi-studio/ui";

const MonacoEditor = dynamic(() => import("@monaco-editor/react"), {
  ssr: false,
  loading: () => <LoadingState label="Initializing Monaco source inspector..." />,
});

function inferLanguage(filename: string): string {
  const lower = filename.toLowerCase();
  if (
    lower.endsWith(".sv") ||
    lower.endsWith(".svh") ||
    lower.endsWith(".v") ||
    lower.endsWith(".vh")
  ) {
    return "systemverilog";
  }
  if (lower.endsWith(".json")) return "json";
  if (lower.endsWith(".yaml") || lower.endsWith(".yml")) return "yaml";
  if (lower.endsWith(".py")) return "python";
  if (lower.endsWith(".tcl") || lower.endsWith(".sdc") || lower.endsWith(".xdc")) return "tcl";
  if (lower.endsWith(".md")) return "markdown";
  return "plaintext";
}

export function CodeViewer({
  filename,
  content,
  height = "380px",
}: {
  filename: string;
  content: string;
  height?: string;
}) {
  return (
    <div className="overflow-hidden rounded-[4px] border border-[#1e2430] bg-[#0a0d12]">
      <MonacoEditor
        height={height}
        language={inferLanguage(filename)}
        value={content}
        theme="vs-dark"
        options={{
          readOnly: true,
          minimap: { enabled: false },
          fontSize: 12,
          lineNumbersMinChars: 3,
          scrollBeyondLastLine: false,
          wordWrap: "off",
          renderLineHighlight: "line",
          fontFamily: "var(--font-mono), 'JetBrains Mono', ui-monospace, SFMono-Regular, monospace",
        }}
      />
    </div>
  );
}

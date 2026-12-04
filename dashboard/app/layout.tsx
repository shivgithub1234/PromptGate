import type { Metadata } from "next";
import "./globals.css";
export const metadata: Metadata = { title: "PromptGate — LLM control plane", description: "Inspect, cache, and control your LLM traffic." };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}

import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-mono" });

export const metadata: Metadata = {
  title: "VLSI Studio — Digital ASIC EDA Platform",
  description:
    "Web-based Digital ASIC Electronic Design Automation foundation (Milestone M1).",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${mono.variable} dark`}>
      <body className="min-h-screen bg-[#090b10] font-sans text-[#f1f5f9] antialiased">
        {children}
      </body>
    </html>
  );
}

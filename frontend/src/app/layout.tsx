import type { Metadata } from "next";
import { IBM_Plex_Mono, IBM_Plex_Sans, Newsreader } from "next/font/google";
import { Sidebar } from "@/components/sidebar";
import "./globals.css";

// next/font downloads these at build time and serves them locally — no runtime fetches.
const display = Newsreader({ subsets: ["latin"], variable: "--font-newsreader", style: ["normal", "italic"] });
const sans = IBM_Plex_Sans({ subsets: ["latin"], weight: ["400", "500", "600"], variable: "--font-plex-sans" });
const mono = IBM_Plex_Mono({ subsets: ["latin"], weight: ["400", "500"], variable: "--font-plex-mono" });

export const metadata: Metadata = {
  title: { default: "RenderGrid AI", template: "%s · RenderGrid AI" },
  description: "Local-first media processing and workload orchestration.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${display.variable} ${sans.variable} ${mono.variable}`}>
      <body className="min-h-screen">
        <div className="lg:grid lg:grid-cols-[248px_1fr]">
          <Sidebar />
          <main className="min-w-0 px-4 pb-16 sm:px-8 lg:px-12">{children}</main>
        </div>
      </body>
    </html>
  );
}

import { AlertCircle } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function ErrorMsg({ children, className }: { children?: ReactNode; className?: string }) {
  if (!children) return null;
  return (
    <p className={cn("err", className)} role="alert">
      <AlertCircle className="size-4" aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}

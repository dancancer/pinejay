import { AlertCircle } from "lucide-react";
import type { ReactNode } from "react";

export function ErrorMsg({ children }: { children?: ReactNode }) {
  if (!children) return null;
  return (
    <p className="err" role="alert">
      <AlertCircle className="size-4" aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}

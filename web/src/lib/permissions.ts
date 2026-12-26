import { createContext, useContext } from "react";
import type { Permission } from "../types";

export const Permissions = createContext<readonly Permission[]>([]);
export function useCan() {
  const rights = useContext(Permissions);
  return (key: Permission) => rights.includes(key);
}

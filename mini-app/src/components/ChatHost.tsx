import { createContext, useContext, useState, type ReactNode } from "react";
import type { ApiAuth } from "../api/client";
import Conversation from "./Conversation";

const Open = createContext<(base: string) => void>(() => {});

/** Opens the conversation at this address of the server: of a client or of a visit. */
export const useChat = () => useContext(Open);

/** Lists reload by themselves and lose lines. The open conversation stands beside them, so nobody is thrown out while reading. */
export default function ChatHost({ initData, children }: { initData: ApiAuth; children: ReactNode }) {
  const [base, setBase] = useState("");
  return (
    <Open.Provider value={setBase}>
      {children}
      {base && <Conversation key={base} base={base} initData={initData} onClose={() => setBase("")} />}
    </Open.Provider>
  );
}

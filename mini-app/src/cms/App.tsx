import { useEffect, useState } from "react";
import { apiPost } from "../api/client";
import ChatHost from "../components/ChatHost";
import Layout, { sections } from "../components/Layout";
import Dashboard from "../pages/Dashboard";
import Orders from "../pages/Orders";
import Chats from "../pages/Chats";
import Measurements from "../pages/Measurements";
import PricingEditor from "../pages/PricingEditor";
import Settings from "../pages/Settings";
import Gallery from "../pages/Gallery";
import { clearAuth, getAccessToken, isMaster } from "../auth";
import Login from "./Login";

export type Page =
  | "dashboard"
  | "orders"
  | "chats"
  | "measurements"
  | "pricing"
  | "gallery"
  | "settings";

/** CMS auth token — passed as { jwt: true } to signal global-auth path in client.ts */
const CMS_AUTH = { jwt: true } as const;

function currentPage() {
  const pages = sections(isMaster());
  // The page of materials is a part of the price page now. Old links still work.
  if (location.hash === "#materials" && !isMaster()) return "pricing";
  if (location.hash === "#clients" && !isMaster()) return "chats";
  return pages.find(item => "#" + item.id === location.hash.split("/")[0])?.id ?? pages[0].id;
}

export default function CmsApp() {
  const [page, setPage] = useState<Page>(currentPage);
  const [loggedIn, setLoggedIn] = useState(() => Boolean(getAccessToken()));

  useEffect(() => {
    document.documentElement.style.colorScheme = "light";
    let shown = currentPage();
    const navigate = () => {
      const next = currentPage();
      setPage(next);
      // A conversation opens over the list and closes back to the same place in it.
      if (next !== "chats" || shown !== "chats") window.scrollTo(0, 0);
      shown = next;
    };
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);

  const handleLogout = () => {
    void apiPost("/api/auth/logout", {}, {}).catch(() => {});
    clearAuth();
    setLoggedIn(false);
  };

  if (!loggedIn) {
    return <Login onSuccess={() => { setPage(currentPage()); setLoggedIn(true); }} />;
  }

  const content = (() => {
    if (page === "orders") return <Orders initData={CMS_AUTH} />;
    if (page === "chats") return <Chats initData={CMS_AUTH} />;
    if (page === "measurements") return <Measurements initData={CMS_AUTH} />;
    if (page === "pricing") return <PricingEditor initData={CMS_AUTH} />;
    if (page === "gallery") return <Gallery initData={CMS_AUTH} />;
    if (page === "settings") return <Settings initData={CMS_AUTH} />;
    return <Dashboard initData={CMS_AUTH} />;
  })();

  return (
    <Layout master={isMaster()} page={page} onLogout={handleLogout}>
      <ChatHost key={page} initData={CMS_AUTH}>{content}</ChatHost>
    </Layout>
  );
}

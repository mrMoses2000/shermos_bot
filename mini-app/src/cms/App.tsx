import { useEffect, useState } from "react";
import { apiPost } from "../api/client";
import Layout, { sections } from "../components/Layout";
import Dashboard from "../pages/Dashboard";
import Orders from "../pages/Orders";
import Clients from "../pages/Clients";
import Measurements from "../pages/Measurements";
import PricingEditor from "../pages/PricingEditor";
import Settings from "../pages/Settings";
import Gallery from "../pages/Gallery";
import { clearAuth, getAccessToken } from "../auth";
import Login from "./Login";

export type Page =
  | "dashboard"
  | "orders"
  | "clients"
  | "measurements"
  | "pricing"
  | "gallery"
  | "settings";

/** CMS auth token — passed as { jwt: true } to signal global-auth path in client.ts */
const CMS_AUTH = { jwt: true } as const;

function isMaster() {
  const encoded = getAccessToken()?.split(".")[1];
  if (!encoded) return false;
  try { return JSON.parse(atob(encoded.replace(/-/g, "+").replace(/_/g, "/"))).role === "master"; }
  catch { return false; }
}

function currentPage() {
  const pages = sections(isMaster());
  if (location.hash === "#gallery/add" && !isMaster()) return "gallery";
  // The page of materials is a part of the price page now. Old links still work.
  if (location.hash === "#materials" && !isMaster()) return "pricing";
  return pages.find(item => "#" + item.id === location.hash)?.id ?? pages[0].id;
}

export default function CmsApp() {
  const [page, setPage] = useState<Page>(currentPage);
  const [loggedIn, setLoggedIn] = useState(() => Boolean(getAccessToken()));

  useEffect(() => {
    document.documentElement.style.colorScheme = "light";
    const navigate = () => {
      setPage(currentPage());
      window.scrollTo(0, 0);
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
    if (page === "clients") return <Clients initData={CMS_AUTH} />;
    if (page === "measurements") return <Measurements initData={CMS_AUTH} />;
    if (page === "pricing") return <PricingEditor initData={CMS_AUTH} />;
    if (page === "gallery") return <Gallery initData={CMS_AUTH} />;
    if (page === "settings") return <Settings initData={CMS_AUTH} />;
    return <Dashboard initData={CMS_AUTH} />;
  })();

  return (
    <Layout master={isMaster()} page={page} onLogout={handleLogout}>
      {content}
    </Layout>
  );
}

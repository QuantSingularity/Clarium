import React, { useEffect, useState } from "react";
import { Routes, Route } from "react-router-dom";
import Layout from "./components/Layout";
import SignIn from "./components/SignIn";
import { session, SIGNED_OUT } from "./api";
import Dashboard from "./pages/Dashboard";
import KYCPage from "./pages/KYCPage";
import AMLPage from "./pages/AMLPage";
import AuditPage from "./pages/AuditPage";
import WebhooksPage from "./pages/WebhooksPage";
import RulesPage from "./pages/RulesPage";

export default function App() {
  const [signedIn, setSignedIn] = useState(() => Boolean(session.get()));

  useEffect(() => {
    const onSignedOut = () => setSignedIn(false);
    window.addEventListener(SIGNED_OUT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT, onSignedOut);
  }, []);

  if (!signedIn) return <SignIn onSignedIn={() => setSignedIn(true)} />;

  const signOut = () => {
    session.clear();
    setSignedIn(false);
  };

  return (
    <Layout onSignOut={signOut}>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/kyc" element={<KYCPage />} />
        <Route path="/aml" element={<AMLPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/webhooks" element={<WebhooksPage />} />
        <Route path="/rules" element={<RulesPage />} />
      </Routes>
    </Layout>
  );
}

import React, { useState } from "react";
import { admin, session } from "../api";
import { Alert, Button, Card, Input, colors } from "./UI";

export default function SignIn({ onSignedIn }) {
  const [key, setKey] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    session.set(key.trim());
    try {
      await admin.stats();
      onSignedIn();
    } catch (e) {
      session.clear();
      setError(
        e.response?.status === 401 || e.response?.status === 403
          ? "That key does not have administrator access."
          : "Could not reach the API. Check that it is running.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <main
      style={{
        minHeight: "100vh",
        display: "grid",
        placeItems: "center",
        padding: "16px",
        background: colors.bg,
      }}
    >
      <Card style={{ width: "100%", maxWidth: "380px" }}>
        <h1 style={{ fontSize: "18px", color: colors.text }}>
          Sign in to Clarium
        </h1>
        <p
          style={{
            fontSize: "13px",
            color: colors.muted,
            margin: "8px 0 16px",
          }}
        >
          Use the key from ADMIN_API_KEYS in your .env file, without the name.
        </p>
        {error && <Alert type="error" message={error} />}
        <form onSubmit={submit}>
          <Input
            label="Administrator API key"
            type="password"
            autoComplete="current-password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          <Button disabled={!key.trim() || busy}>
            {busy ? "Signing in" : "Sign in"}
          </Button>
        </form>
      </Card>
    </main>
  );
}

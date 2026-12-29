import { fireEvent, render, screen } from "@testing-library/react";
import React from "react";
import { describe, expect, it, vi } from "vitest";

import { admin, aml, kyc, session } from "../api";
import App from "../App";
import SignIn from "../components/SignIn";
import AMLPage from "../pages/AMLPage";
import KYCPage from "../pages/KYCPage";

const signIn = () => {
  fireEvent.change(screen.getByLabelText("Administrator API key"), {
    target: { value: "secret-key" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
};

describe("sign in", () => {
  it("is required before the dashboard is shown", () => {
    render(<App />);
    expect(screen.getByText("Sign in to Clarium")).toBeInTheDocument();
  });

  it("rejects a bad key and forgets it", async () => {
    vi.spyOn(admin, "stats").mockRejectedValue({ response: { status: 401 } });
    const onSignedIn = vi.fn();
    render(<SignIn onSignedIn={onSignedIn} />);
    signIn();
    expect(
      await screen.findByText("That key does not have administrator access."),
    ).toBeInTheDocument();
    expect(session.get()).toBeNull();
    expect(onSignedIn).not.toHaveBeenCalled();
  });

  it("keeps a good key for the tab", async () => {
    vi.spyOn(admin, "stats").mockResolvedValue({ data: {} });
    const onSignedIn = vi.fn();
    render(<SignIn onSignedIn={onSignedIn} />);
    signIn();
    await vi.waitFor(() => expect(onSignedIn).toHaveBeenCalled());
    expect(session.get()).toBe("secret-key");
  });
});

const amlCase = (status) => ({
  id: 1,
  transaction_id: "txn-1",
  amount: 5,
  currency: "USD",
  jurisdiction: "US",
  risk_score: 1,
  flagged: true,
  flag_reasons: [],
  status,
  checked_at: "2026-01-01T00:00:00Z",
});

describe("AML case actions", () => {
  it.each([
    ["blocked", ["Escalate"]],
    ["flagged", ["Mark Under Review", "Escalate", "Clear"]],
    ["cleared", []],
  ])("offers only valid actions when %s", async (status, expected) => {
    vi.spyOn(aml, "flags").mockResolvedValue({ data: [amlCase(status)] });
    render(<AMLPage />);
    fireEvent.click(await screen.findByText("txn-1"));
    for (const label of ["Mark Under Review", "Escalate", "Clear"]) {
      expect(screen.queryByRole("button", { name: label }) !== null).toBe(
        expected.includes(label),
      );
    }
  });
});

describe("KYC review", () => {
  it.each([
    ["review", true],
    ["verified", false],
  ])("allows a decision when %s: %s", async (status, allowed) => {
    vi.spyOn(kyc, "queue").mockResolvedValue({
      data: [{ user_id: "u1", status, full_name: "Alice Johnson" }],
    });
    render(<KYCPage />);
    fireEvent.click(await screen.findByText("u1"));
    expect(
      screen.queryByRole("button", { name: "Submit Decision" }) !== null,
    ).toBe(allowed);
    expect(
      screen.getByRole("button", { name: "Download document" }),
    ).toBeInTheDocument();
  });

  it("downloads the document through the API", async () => {
    vi.spyOn(kyc, "queue").mockResolvedValue({
      data: [{ user_id: "u1", status: "review" }],
    });
    const fetched = vi.spyOn(kyc, "document").mockResolvedValue({
      data: new Blob(["x"], { type: "image/png" }),
    });
    URL.createObjectURL = vi.fn(() => "blob:test");
    URL.revokeObjectURL = vi.fn();
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    render(<KYCPage />);
    fireEvent.click(await screen.findByText("u1"));
    fireEvent.click(screen.getByRole("button", { name: "Download document" }));

    await vi.waitFor(() => expect(click).toHaveBeenCalled());
    expect(fetched).toHaveBeenCalledWith("u1");
  });

  it("stays open while the reviewer rejects with notes", async () => {
    vi.spyOn(kyc, "queue").mockResolvedValue({
      data: [{ user_id: "u1", status: "review" }],
    });
    const review = vi.spyOn(kyc, "review").mockResolvedValue({ data: {} });

    render(<KYCPage />);
    fireEvent.click(await screen.findByText("u1"));
    // The page filter has a "rejected" button too; the dialog's comes last.
    fireEvent.click(screen.getAllByRole("button", { name: "rejected" }).at(-1));
    const notes = screen.getByLabelText("Reviewer Notes");
    fireEvent.click(notes);
    fireEvent.change(notes, { target: { value: "Photo mismatch" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit Decision" }));

    await vi.waitFor(() =>
      expect(review).toHaveBeenCalledWith("u1", {
        status: "rejected",
        reviewer_notes: "Photo mismatch",
      }),
    );
  });
});

describe("KYC tamper signals", () => {
  it("are shown to the reviewer", async () => {
    vi.spyOn(kyc, "queue").mockResolvedValue({
      data: [
        {
          user_id: "u1",
          status: "review",
          fraud_signals: ["document_number_reused"],
        },
      ],
    });
    render(<KYCPage />);
    fireEvent.click(await screen.findByText("u1"));
    expect(
      screen.getByText("Check carefully: document number reused"),
    ).toBeInTheDocument();
  });
});

describe("KYC sanctions matches", () => {
  const flagged = {
    user_id: "u1",
    status: "review",
    date_of_birth: "1968-03-14",
    sanctions: {
      status: "possible_match",
      list_version: "v1",
      match_count: 1,
      matches: [
        {
          ent_num: 90001,
          listed_name: "EXAMPLE, Person",
          program: "EXAMPLE-EO1",
          explanation: "Exact primary match on example, person.",
          listed_births: ["14 Mar 1968"],
        },
      ],
    },
  };

  it("are explained and need a note before approval", async () => {
    vi.spyOn(kyc, "queue").mockResolvedValue({ data: [flagged] });
    render(<KYCPage />);
    fireEvent.click(await screen.findByText("u1"));
    expect(screen.getByText("EXAMPLE, Person")).toBeInTheDocument();
    const submit = screen.getByRole("button", { name: "Submit Decision" });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Reviewer Notes"), {
      target: { value: "Different person, checked passport" },
    });
    expect(submit).toBeEnabled();
  });
});

describe("AML dialog", () => {
  it("stays open when its content is clicked", async () => {
    vi.spyOn(aml, "flags").mockResolvedValue({ data: [amlCase("flagged")] });
    render(<AMLPage />);
    fireEvent.click(await screen.findByText("txn-1"));
    fireEvent.click(screen.getByText("Rules:"));
    expect(
      screen.getByRole("button", { name: "Escalate" }),
    ).toBeInTheDocument();
  });
});

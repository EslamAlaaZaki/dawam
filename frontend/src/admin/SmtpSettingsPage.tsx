"use client";

import { Send } from "lucide-react";
import { useState, type FormEvent } from "react";

import {
  useClearSmtpSettings,
  useSaveSmtpSettings,
  useSendTestEmail,
  useSmtpSettings,
  type SmtpSettings,
  type SmtpSettingsInput,
} from "../api/mail";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { Loading } from "../shell/Loading";
import { ErrorText, NativeSelect, labelClasses } from "./parts";
import { SettingsCard, SettingsPageHeading, SettingsSection } from "./SettingsSection";

const SECURITY_OPTIONS: {
  value: SmtpSettingsInput["security"];
  label: string;
}[] = [
  { value: "starttls", label: "STARTTLS (usually port 587)" },
  { value: "tls", label: "TLS from the start (usually port 465)" },
  { value: "none", label: "None: plain SMTP (usually port 25)" },
];

export function SmtpSettingsPage() {
  const settings = useSmtpSettings();
  if (settings.isPending) {
    return <Loading />;
  }
  if (settings.isError) {
    return (
      <ErrorText>
        Could not load the SMTP settings: {settings.error.message}
      </ErrorText>
    );
  }
  return (
    <section className="flex max-w-238 flex-col gap-6">
      <SettingsPageHeading
        title="Email server"
        enabled={Boolean(settings.data)}
        description={
          settings.data
            ? "DAWAM sends email through this SMTP server."
            : "SMTP is off: links DAWAM would email (such as password resets) are listed under " +
              "Links to share, for you to pass on."
        }
      />
      {/* Remount the form when the saved settings change, so it shows them. */}
      <SmtpForm
        key={settings.data?.updated_at ?? "none"}
        saved={settings.data}
      />
      {settings.data && <TestEmail />}
    </section>
  );
}

function SmtpForm({ saved }: { saved: SmtpSettings | null }) {
  const save = useSaveSmtpSettings();
  const clear = useClearSmtpSettings();
  const [turningOff, setTurningOff] = useState(false);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const username = String(form.get("username") ?? "").trim();
    const password = String(form.get("password") ?? "");
    const body: SmtpSettingsInput = {
      host: String(form.get("host") ?? "").trim(),
      port: Number(form.get("port")),
      security: String(form.get("security")) as SmtpSettingsInput["security"],
      sender: String(form.get("sender") ?? "").trim(),
      username: username || null,
    };
    // Left empty: keep the saved password (the API then leaves it as it is).
    if (password) {
      body.password = password;
    }
    save.mutate(body, {
      onSuccess: () => toast.success("SMTP settings saved."),
    });
  }

  return (
    <SettingsSection
      title="SMTP server"
      description="Where DAWAM's email goes out. With SMTP off, links DAWAM would email are listed under Links to share."
      onSubmit={onSubmit}
      formLabel="SMTP settings"
    >
      <SettingsCard
        footer={
          <>
            {saved && (
              <Button
                type="button"
                variant="secondary"
                className="text-danger-strong"
                onClick={() => setTurningOff(true)}
              >
                Turn SMTP off
              </Button>
            )}
            <Button type="submit" variant="primary" className="ms-auto" disabled={save.isPending}>
              Save
            </Button>
          </>
        }
      >
        <div className="grid grid-cols-6 gap-4 p-5">
          <label className={`${labelClasses} col-span-4`}>
            SMTP host
            <Input name="host" className="h-8 font-mono" defaultValue={saved?.host ?? ""} required />
          </label>
          <label className={`${labelClasses} col-span-2`}>
            Port
            <Input
              name="port"
              type="number"
              className="h-8"
              min={1}
              max={65535}
              defaultValue={saved?.port ?? 587}
              required
            />
          </label>
          <label className={`${labelClasses} col-span-full`}>
            Encryption
            <NativeSelect
              name="security"
              className="h-8"
              defaultValue={saved?.security ?? "starttls"}
            >
              {SECURITY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </NativeSelect>
          </label>
          <div className={`${labelClasses} col-span-3`}>
            <label htmlFor="smtp-username">Username</label>
            <Input
              id="smtp-username"
              name="username"
              aria-describedby="smtp-username-help"
              className="h-8"
              autoComplete="off"
              defaultValue={saved?.username ?? ""}
            />
            <p id="smtp-username-help" className="font-normal text-muted-foreground">
              Empty if the server needs no sign-in.
            </p>
          </div>
          <label className={`${labelClasses} col-span-3`}>
            Password
            <Input
              name="password"
              type="password"
              className="h-8"
              autoComplete="new-password"
              placeholder={saved?.has_password ? "Saved: leave empty to keep it" : ""}
            />
          </label>
          <label className={`${labelClasses} col-span-full`}>
            From address
            <Input
              name="sender"
              type="email"
              className="h-8"
              defaultValue={saved?.sender ?? ""}
              required
            />
          </label>
          {save.isError && (
            <div className="col-span-full"><ErrorText>{save.error.message}</ErrorText></div>
          )}
        </div>
      </SettingsCard>
      <ConfirmDialog
        open={turningOff}
        onOpenChange={(next) => {
          if (!next) clear.reset();
          setTurningOff(next);
        }}
        title="Turn SMTP off?"
        description="The saved server settings are removed. Links DAWAM would email are listed under Links to share instead."
        confirmLabel="Turn SMTP off"
        pending={clear.isPending}
        error={clear.error}
        onConfirm={() => clear.mutate(undefined, { onSuccess: () => setTurningOff(false) })}
      />
    </SettingsSection>
  );
}

function TestEmail() {
  const send = useSendTestEmail();
  const [to, setTo] = useState("");

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    send.mutate(to.trim() || null, {
      onSuccess: (sent) => toast.success(`Test email sent to ${sent.to}.`),
    });
  }

  return (
    <SettingsSection
      title="Send a test email"
      description="Check the saved settings work."
      onSubmit={onSubmit}
      formLabel="Test email"
    >
      <SettingsCard>
        <div className="flex flex-col gap-2 p-5">
          <div className="flex flex-wrap items-end gap-2">
            <label className={`${labelClasses} flex-[1_1_240px]`}>
              Send to
              <Input
                name="to"
                type="email"
                className="h-8"
                placeholder="Your own address"
                value={to}
                onChange={(e) => setTo(e.target.value)}
              />
            </label>
            <Button type="submit" variant="secondary" disabled={send.isPending}>
              <Send aria-hidden="true" />
              Send test
            </Button>
          </div>
          {send.isError && <ErrorText>{send.error.message}</ErrorText>}
        </div>
      </SettingsCard>
    </SettingsSection>
  );
}

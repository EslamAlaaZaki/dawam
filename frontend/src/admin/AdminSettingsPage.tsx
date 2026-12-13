"use client";

import { useState, type FormEvent } from "react";

import {
  useAdminSettings,
  useUpdateAdminSettings,
  type AdminSettings,
} from "../api/admin";
import { useMe } from "../api/queries";
import { Button } from "../components/ui/button";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { Textarea } from "../components/ui/textarea";
import { Loading } from "../shell/Loading";
import { ErrorText, labelClasses } from "./parts";
import { SettingsCard, SettingsPageHeading, SettingsSection } from "./SettingsSection";

/** Installation-wide settings; only admins can read or change them (the API enforces it). */
export function AdminSettingsPage() {
  const me = useMe();
  const isAdmin = me.data?.system_role === "admin";
  const settings = useAdminSettings({ enabled: isAdmin });
  // Kept here, not in the form, so its outcome outlives the form's remount after a save.
  const update = useUpdateAdminSettings();

  let content;
  if (!isAdmin) {
    content = (
      <p className="text-muted-foreground">Only admins can change these settings.</p>
    );
  } else if (settings.isPending) {
    content = <Loading />;
  } else if (settings.isError) {
    content = (
      <ErrorText>
        Could not load the settings: {settings.error.message}
      </ErrorText>
    );
  } else {
    // Keyed by the saved values, so the form shows them again after every save.
    content = (
      <RegistrationForm
        key={JSON.stringify(settings.data)}
        settings={settings.data}
        update={update}
      />
    );
  }
  return (
    <section className="flex max-w-238 flex-col gap-6">
      <SettingsPageHeading
        title="Sign-up"
        description="Who can create an account on this DAWAM server."
      />
      {content}
    </section>
  );
}

function RegistrationForm({
  settings,
  update,
}: {
  settings: AdminSettings;
  update: ReturnType<typeof useUpdateAdminSettings>;
}) {
  const { registration } = settings;
  const [enabled, setEnabled] = useState(registration.enabled);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    update.mutate(
      {
        registration: {
          enabled,
          allowed_email_domains: String(form.get("domains") ?? "")
            .split(/[\s,]+/)
            .filter(Boolean),
        },
      },
      { onSuccess: () => toast.success("Settings saved.") },
    );
  }

  return (
    <SettingsSection
      title="Self-registration"
      description="Who can create an account without an invitation."
      onSubmit={onSubmit}
    >
      <SettingsCard
        footer={
          <Button type="submit" variant="primary" className="ms-auto" disabled={update.isPending}>
            Save
          </Button>
        }
      >
        <div className="flex flex-col gap-5 p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <label htmlFor="registration-enabled" className="font-medium">
                Allow self-registration
              </label>
              <p id="registration-help" className="mt-0.5 text-muted-foreground">
                When off, people join only through an invitation.
              </p>
            </div>
            <Switch
              id="registration-enabled"
              aria-describedby="registration-help"
              className="mt-0.5"
              checked={enabled}
              onCheckedChange={setEnabled}
            />
          </div>
          <div className={labelClasses}>
            <label htmlFor="registration-domains">Allowed email domains</label>
            <Textarea
              id="registration-domains"
              aria-describedby="registration-domains-help"
              name="domains"
              rows={4}
              className="font-mono"
              defaultValue={registration.allowed_email_domains.join("\n")}
              placeholder="example.com"
            />
            <p id="registration-domains-help" className="text-base font-normal text-muted-foreground">
              One domain per line. Empty lets any email address sign up. A
              domain matches exactly, so list subdomains on their own lines.
            </p>
          </div>
          {update.isError && <ErrorText>{update.error.message}</ErrorText>}
        </div>
      </SettingsCard>
    </SettingsSection>
  );
}

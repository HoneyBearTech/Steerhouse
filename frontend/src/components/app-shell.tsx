import { ChevronDown, Menu, X } from "lucide-react";
import * as React from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

import { Mark } from "@/components/brand";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useAuth } from "@/context/auth-context";
import { DENSITIES, setDensity, useDensity, type Density } from "@/lib/density";
import { isWideRoute } from "@/lib/layout";
import { setTheme, THEMES, useTheme, type Theme } from "@/lib/theme";
import { cn } from "@/lib/utils";

interface NavEntry {
  to: string;
  label: string;
}

const linkClass = ({ isActive }: { isActive: boolean }) =>
  cn(
    "text-sm text-muted-foreground transition-colors duration-150 hover:text-foreground",
    isActive && "text-primary",
  );
// In the phone/tablet menu every link gets a finger-sized hit area.
const menuLinkClass = (state: { isActive: boolean }) => cn(linkClass(state), "block py-2 pointer-coarse:py-3");

/** The links this person may use, split into everyday pages and administration. */
function useNavEntries(): { main: NavEntry[]; admin: NavEntry[] } {
  const { user, can } = useAuth();
  const isAdmin = user?.role === "admin";
  const canSeeProjects = isAdmin || !!user?.projects.some((p) => p.role === "admin");
  const canSeeNotifications =
    isAdmin || !!user?.projects.some((p) => p.permissions.includes("notifications:manage"));
  const main: (NavEntry & { show?: boolean })[] = [
    { to: "/", label: "Dashboard" },
    { to: "/playbooks", label: "Playbooks" },
    { to: "/inventories", label: "Inventories" },
    { to: "/runs", label: "Runs" },
    { to: "/templates", label: "Templates" },
    { to: "/credentials", label: "Credentials", show: can("secrets:list") },
    { to: "/vault", label: "Vault", show: can("secrets:list") },
    { to: "/galaxy", label: "Galaxy" },
  ];
  const admin: (NavEntry & { show?: boolean })[] = [
    { to: "/projects", label: "Projects", show: canSeeProjects },
    { to: "/users", label: "Users", show: can("users:manage") },
    { to: "/audit", label: "Audit log", show: can("audit:read") },
    { to: "/workers", label: "Workers", show: can("workers:read") },
    { to: "/notifications", label: "Notifications", show: canSeeNotifications },
  ];
  return {
    main: main.filter((e) => e.show !== false),
    admin: admin.filter((e) => e.show !== false),
  };
}

const ALL_PROJECTS = "__all__";

function ProjectSwitcher({ className }: { className?: string }) {
  const { user, activeProjectId, setActiveProject } = useAuth();
  if (!user || user.projects.length === 0) return null;

  const isAdmin = user.role === "admin";
  if (!isAdmin && user.projects.length === 1) {
    return <span className={cn("text-sm text-muted-foreground", className)}>{user.projects[0]?.name}</span>;
  }

  return (
    <Select
      value={activeProjectId === null ? ALL_PROJECTS : String(activeProjectId)}
      onValueChange={(value) => setActiveProject(value === ALL_PROJECTS ? null : Number(value))}
    >
      <SelectTrigger className={cn("h-8 w-40 text-sm", className)} aria-label="Active project">
        <span className="min-w-0 truncate">
          <SelectValue />
        </span>
      </SelectTrigger>
      <SelectContent>
        {isAdmin && <SelectItem value={ALL_PROJECTS}>All projects</SelectItem>}
        {user.projects.map((project) => (
          <SelectItem key={project.id} value={String(project.id)}>
            {project.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function roleLabel(user: ReturnType<typeof useAuth>["user"], projectRole: string | undefined): string {
  if (user?.role === "admin") return "global admin";
  return projectRole ?? "no project";
}

function AdminMenu({ entries }: { entries: NavEntry[] }) {
  const location = useLocation();
  const active = entries.some((e) => location.pathname.startsWith(e.to));
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        className={cn(
          "flex items-center gap-1 rounded-sm text-sm text-muted-foreground transition-colors duration-150 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          active && "text-primary",
        )}
      >
        Admin
        <ChevronDown aria-hidden="true" className="size-3.5" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {/* Real links, so they open in a new tab and can be copied like every other page. */}
        {entries.map((entry) => (
          <DropdownMenuItem key={entry.to} asChild>
            <Link to={entry.to}>{entry.label}</Link>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function UserMenu() {
  const { user, logout, activeProject } = useAuth();
  const { theme } = useTheme();
  const density = useDensity();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" className="gap-1 text-muted-foreground hover:text-foreground">
          {user?.username}
          <ChevronDown aria-hidden="true" className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>
          Signed in as <span className="text-foreground">{user?.username}</span> ({roleLabel(user, activeProject?.role)})
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={theme} onValueChange={(value) => setTheme(value as Theme)}>
          {THEMES.map((option) => (
            <DropdownMenuRadioItem key={option.value} value={option.value} onSelect={(event) => event.preventDefault()}>
              {option.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Density</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          aria-label="Density"
          value={density}
          onValueChange={(value) => setDensity(value as Density)}
        >
          {DENSITIES.map((option) => (
            <DropdownMenuRadioItem key={option.value} value={option.value} onSelect={(event) => event.preventDefault()}>
              {option.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link to="/account">Account</Link>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => logout()}>Log out</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The theme as a row of buttons, for the phone/tablet menu. */
function ThemeButtons() {
  const { theme } = useTheme();
  return (
    <fieldset className="flex flex-wrap items-center gap-2">
      <legend className="float-left text-sm text-muted-foreground">Theme</legend>
      {THEMES.map((option) => (
        <Button
          key={option.value}
          variant={theme === option.value ? "secondary" : "ghost"}
          size="sm"
          aria-pressed={theme === option.value}
          onClick={() => setTheme(option.value)}
        >
          {option.label}
        </Button>
      ))}
    </fieldset>
  );
}

/** The density as a row of buttons, for the phone/tablet menu. */
function DensityButtons() {
  const density = useDensity();
  return (
    <fieldset className="flex flex-wrap items-center gap-2">
      <legend className="float-left text-sm text-muted-foreground">Density</legend>
      {DENSITIES.map((option) => (
        <Button
          key={option.value}
          variant={density === option.value ? "secondary" : "ghost"}
          size="sm"
          aria-pressed={density === option.value}
          onClick={() => setDensity(option.value)}
        >
          {option.label}
        </Button>
      ))}
    </fieldset>
  );
}

/** The menu below wide-desktop width (1280 px): every link, the project, the account, the theme, the density and logging out. */
function MobileMenu({ main, admin, onClose }: { main: NavEntry[]; admin: NavEntry[]; onClose: () => void }) {
  const { user, logout, activeProject } = useAuth();
  return (
    <nav id="mobile-menu" aria-label="Main" className="flex flex-col gap-4 border-t border-border py-4 xl:hidden">
      <ProjectSwitcher className="w-full sm:hidden" />
      <ul className="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3">
        {main.map((entry) => (
          <li key={entry.to}>
            <NavLink to={entry.to} end={entry.to === "/"} className={menuLinkClass} onClick={onClose}>
              {entry.label}
            </NavLink>
          </li>
        ))}
      </ul>
      {admin.length > 0 && (
        <div className="flex flex-col gap-2 border-t border-border pt-3">
          <p className="text-xs font-medium text-muted-foreground">Admin</p>
          <ul className="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3">
            {admin.map((entry) => (
              <li key={entry.to}>
                <NavLink to={entry.to} className={menuLinkClass} onClick={onClose}>
                  {entry.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-3 border-t border-border pt-4">
        <span className="text-sm text-muted-foreground">
          {user?.username} ({roleLabel(user, activeProject?.role)})
        </span>
        <NavLink to="/account" className={menuLinkClass} onClick={onClose}>
          Account
        </NavLink>
        <Button variant="outline" size="sm" onClick={() => logout()}>
          Log out
        </Button>
      </div>
      <ThemeButtons />
      <DensityButtons />
    </nav>
  );
}

export function AppShell() {
  const { user, activeProjectId } = useAuth();
  const { main, admin } = useNavEntries();
  // From the address, not the lazily loaded page, so nothing jumps once the page arrives.
  const wide = isWideRoute(useLocation().pathname);
  const [menuOpen, setMenuOpen] = React.useState(false);
  const isAdmin = user?.role === "admin";
  const hasNoProject = !!user && !isAdmin && user.projects.length === 0;

  return (
    <div className="min-h-screen bg-background">
      <a
        href="#content"
        className="sr-only rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground focus:not-sr-only focus:absolute focus:left-4 focus:top-2 focus:z-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
      >
        Skip to content
      </a>
      <header className="border-b border-border">
        {/* Always the wide width on wide screens, so the menu stays put between pages. */}
        <div className="mx-auto max-w-6xl px-4 sm:px-8 2xl:max-w-[90rem]">
          <div className="flex h-14 items-center gap-6">
            <Link
              to="/"
              className="flex shrink-0 items-center gap-2 rounded-sm text-lg font-semibold tracking-tight text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <Mark />
              Steerhouse
            </Link>
            <nav aria-label="Main" className="hidden items-center gap-x-4 xl:flex">
              {main.map((entry) => (
                <NavLink key={entry.to} to={entry.to} end={entry.to === "/"} className={linkClass}>
                  {entry.label}
                </NavLink>
              ))}
              {admin.length > 0 && <AdminMenu entries={admin} />}
            </nav>
            <div className="ml-auto flex items-center gap-2">
              <ProjectSwitcher className="hidden sm:flex" />
              <div className="hidden xl:block">
                <UserMenu />
              </div>
              <Button
                variant="ghost"
                size="sm"
                className="xl:hidden"
                aria-expanded={menuOpen}
                aria-controls="mobile-menu"
                aria-label={menuOpen ? "Close menu" : "Open menu"}
                onClick={() => setMenuOpen((open) => !open)}
              >
                {menuOpen ? <X aria-hidden="true" className="size-5" /> : <Menu aria-hidden="true" className="size-5" />}
              </Button>
            </div>
          </div>
          {menuOpen && <MobileMenu main={main} admin={admin} onClose={() => setMenuOpen(false)} />}
        </div>
      </header>
      {/* The header's width on every page, so the page title lines up under the logo; a page that
          isn't wide keeps its normal width inside it, on the left. */}
      <main id="content" tabIndex={-1} className="mx-auto max-w-6xl px-4 py-6 outline-none sm:p-8 2xl:max-w-[90rem]">
        <div className={cn(!wide && "2xl:max-w-[68rem]")}>
          {hasNoProject ? (
            <div className="flex flex-col gap-2">
              <h1 className="text-xl font-semibold">No project yet</h1>
              <p className="text-sm text-muted-foreground">
                You're not a member of any project, so there's nothing to show. Ask an admin to add you to one.
              </p>
            </div>
          ) : (
            // Re-key on the active project so every page reloads its data when it changes.
            <React.Suspense fallback={<p className="text-sm text-muted-foreground">Loading…</p>}>
              <Outlet key={activeProjectId ?? "all"} />
            </React.Suspense>
          )}
        </div>
      </main>
    </div>
  );
}

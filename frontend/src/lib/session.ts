import { useQuery } from "@tanstack/react-query";
import { ApiError, call, get, setCsrfToken, type Me, type Permission } from "./api";

export function useMe() {
  return useQuery({
    queryKey: ["me"],
    queryFn: async () => {
      try {
        const me = await get<Me>("/me");
        setCsrfToken(me.csrf_token);
        return me;
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null;
        throw error;
      }
    },
  });
}

/** For showing or hiding controls. The API makes the real decision. */
export function can(me: Me | null | undefined, permission: Permission, teamId?: string) {
  const scope = me?.permissions[permission];
  return scope === "any" || (scope === "team" && (!teamId || me!.team_ids.includes(teamId)));
}

export async function signOut() {
  const { data } = await call<{ provider_logout_url: string }>("/auth/logout", { method: "POST" });
  window.location.assign(data.provider_logout_url);
}

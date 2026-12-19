import type { DriveItem } from "../../shared/types";

export interface BreadcrumbCrumb {
    path: string;
    name: string;
}

const ROOT_CRUMB: BreadcrumbCrumb = { path: "/", name: "My Files" };

export function initialMoveTrail(
    items: DriveItem[],
    initialPath: string,
): BreadcrumbCrumb[] {
    return [
        ROOT_CRUMB,
        ...(initialPath === "/"
            ? []
            : [
                  {
                      path: initialPath,
                      name: items[0]?.parent_names?.at(-1) || "Current folder",
                  },
              ]),
    ];
}

export function initialSourceNames(
    items: DriveItem[],
    initialPath: string,
): string[] {
    return [
        ROOT_CRUMB.name,
        ...(initialPath === "/"
            ? []
            : items[0]?.parent_names || ["Current folder"]),
    ];
}

export function breadcrumbsFromFolder(
    breadcrumbs: { path: string; name: string }[],
): { sourceNames: string[]; trail: BreadcrumbCrumb[] } {
    const rest = breadcrumbs.slice(1);
    return {
        sourceNames: [ROOT_CRUMB.name, ...rest.map((crumb) => crumb.name)],
        trail: [
            ROOT_CRUMB,
            ...rest.map((crumb) => ({ path: crumb.path, name: crumb.name })),
        ],
    };
}

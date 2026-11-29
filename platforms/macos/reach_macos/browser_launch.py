"""Startup compatibility for browser profiles created by Reach on macOS."""

# Playwright Python 1.65.2 bundles playwright-core 1.65.1. Chromium keeps the
# last --disable-features value, so adding our exclusion must retain this list.
# https://github.com/microsoft/playwright/blob/v1.65.1/packages/playwright-core/src/server/chromium/chromiumSwitches.ts
# The actual-driver regression checks this snapshot when Playwright is upgraded.
_PLAYWRIGHT_DISABLED_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "DestroyProfileOnBrowserClose",
    "HttpsUpgrades",
    "HttpsFirstBalancedModeAutoEnable",
    "LensOverlay",
    "MediaRouter",
    "PaintHolding",
    "ThirdPartyStoragePartitioning",
    "AvoidCorsURLLoaderRestartOnRedirect",
    "TcpPortRandomizationWin",
    "OptimizationHints",
    "NetworkTimeServiceQuerying",
    "AimEnabled",
    "PreconnectToSearch",
    "msForceBrowserSignIn",
    "msEdgeUpdateLaunchServicesPreferredVersion",
)


def owned_browser_launch_args() -> list[str]:
    """Avoid the browser's update-related app clone without changing OS grants.

    Chromium otherwise clones its application bundle and hard-links the original
    executable at startup. This is separate from the private browser profile and
    can trigger macOS App Management protection when launched from Reach.
    Keep Playwright's other launch defaults, including its Edge updater switches.
    """
    # Some deployed Edge builds use the k-prefixed feature name;
    # current Chromium derives the unprefixed name. Unknown names are ignored.
    # Disabling both covers those builds without changing browser/OS permissions.
    return [
        "--disable-features="
        + ",".join((*_PLAYWRIGHT_DISABLED_FEATURES, "MacAppCodeSignClone", "kMacAppCodeSignClone"))
    ]

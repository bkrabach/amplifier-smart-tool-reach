"""Startup compatibility for browser profiles created by Amplifier Reach on macOS."""

# Playwright Python 1.66.1 bundles playwright-core 1.66.1. Chromium keeps the
# last --disable-features value, so adding our exclusion must retain this list.
# https://github.com/microsoft/playwright/blob/v1.66.1/packages/playwright-core/src/server/chromium/chromiumSwitches.ts
# The actual-driver regression checks this snapshot when Playwright is upgraded.
_PLAYWRIGHT_DISABLED_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "DestroyProfileOnBrowserClose",
    "HttpsUpgrades",
    "HttpsFirstBalancedModeAutoEnable",
    "LensOverlay",
    "MediaRouter",
    "PaintHolding",
    "SuppressFullscreenFromUnfocusedView",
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
    can trigger macOS App Management protection when launched from AmplifierReach.
    Keep Playwright's other launch defaults, including its Edge updater switches.
    """
    return ["--disable-features=" + ",".join((*_PLAYWRIGHT_DISABLED_FEATURES, "MacAppCodeSignClone"))]

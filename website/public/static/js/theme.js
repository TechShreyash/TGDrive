// Applies the saved appearance before the first paint, so that a chosen theme
// never flashes the other one while the application loads. The application then
// takes over in src/shared/theme.ts; its test keeps both in agreement.
(function () {
    var choice = null;
    try {
        choice = window.localStorage.getItem("tgdrive.appearance");
    } catch (error) {
        // Without storage, the page follows the device.
    }
    var dark =
        choice === "dark" ||
        (choice !== "light" &&
            window.matchMedia("(prefers-color-scheme: dark)").matches);
    var root = document.documentElement;
    root.dataset.theme = dark ? "dark" : "light";
    root.style.colorScheme = dark ? "dark" : "light";
    var color = document.querySelector('meta[name="theme-color"]');
    if (color) color.setAttribute("content", dark ? "#11161e" : "#f2f5fa");
})();

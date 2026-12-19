// Apply the saved theme before first paint (dark terminal by default).
document.documentElement.dataset.theme = localStorage.getItem("ai-desk-theme") || "dark";

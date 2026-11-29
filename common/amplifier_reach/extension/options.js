const label = document.querySelector("#label"),
  status = document.querySelector("#status");
chrome.storage.local
  .get(["profile_label"])
  .then((v) => (label.value = v.profile_label || ""));
document.querySelector("#save").onclick = async () => {
  await chrome.storage.local.set({ profile_label: label.value.trim() });
  status.textContent = "Profile name saved.";
};
async function update() {
  try {
    const s = await chrome.runtime.sendMessage({ type: "status" });
    status.textContent = s.connected
      ? "Connected to Amplifier AmplifierReach."
      : s.error || "Open Amplifier Reach on this device to connect.";
  } catch {
    status.textContent = "Extension is starting…";
  }
}
update();
setInterval(update, 2000);

import {byId} from "./connection.js";

byId("login").addEventListener("submit", async event => {
    event.preventDefault();
    byId("submit").disabled = true;
    byId("problem").hidden = true;
    try {
        const response = await fetch("/login", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({username: byId("username").value.trim(), password: byId("password").value})
        });
        if (!response.ok) throw new Error((await response.json()).detail || "Login failed.");
        location.replace("/admin");
    } catch (error) {
        byId("password").value = "";
        byId("problem").textContent = error.message;
        byId("problem").hidden = false;
        byId("submit").disabled = false;
    }
});

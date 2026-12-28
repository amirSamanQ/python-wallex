"use strict";

const fs = require("fs");
const path = require("path");

const PROJECT_ROOT = path.resolve(__dirname, "..");

// Set WALLEX_PYTHON to the full path of python.exe if "python" is not in PATH.
const PYTHON = process.env.WALLEX_PYTHON || "python";

// One PM2 process per section of the account's config.json. Sections with
// "ENABLED": false are left out. The account is named after its folder.
function createAccountApps(accountDir) {
  const account = path.basename(accountDir);
  const configFile = path.join(accountDir, "config.json");
  const logsDir = path.join(accountDir, "logs");
  const config = JSON.parse(fs.readFileSync(configFile, "utf8").replace(/^\uFEFF/, ""));
  const sections = Object.keys(config).filter((name) => config[name].ENABLED !== false);

  // Two bots on one coin would each count the other's coins as their own.
  const sectionByCoin = {};
  for (const name of sections) {
    const coin = config[name].BASE_ASSET;
    if (sectionByCoin[coin]) {
      throw new Error(`${account}: ${sectionByCoin[coin]} and ${name} both trade ${coin}`);
    }
    sectionByCoin[coin] = name;
  }

  fs.mkdirSync(logsDir, { recursive: true });

  return sections.map((name) => ({
    name: `${account}-${name}`,
    script: path.join(PROJECT_ROOT, "market_maker.py"),
    interpreter: PYTHON,
    cwd: PROJECT_ROOT,
    env: {
      CONFIG_FILE: configFile,
      CONFIG_SECTION: name,
      PYTHONUTF8: "1",
      PYTHONUNBUFFERED: "1",
    },
    out_file: path.join(logsDir, `${name}.log`),
    error_file: path.join(logsDir, `${name}.error.log`),
    merge_logs: true,
    autorestart: true,
    max_restarts: 10,
    min_uptime: "3s",
    restart_delay: 5000,
    watch: false,
    instances: 1,
    exec_mode: "fork",
    kill_timeout: 60000, // time to cancel the open order
  }));
}

module.exports = { createAccountApps };

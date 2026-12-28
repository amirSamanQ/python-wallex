"use strict";

const { createAccountApps } = require("../../pm2/app-factory");

module.exports = { apps: createAccountApps(__dirname) };

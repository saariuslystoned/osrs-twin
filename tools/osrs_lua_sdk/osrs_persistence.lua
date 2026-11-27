---@meta
--- Clean-room LuaLS type definitions for the SQLite `Persistence.db`
--- (`PluginData`) dual-scope key-value storage subsystem.
---
--- Backed by SQLite table:
---   `CREATE TABLE IF NOT EXISTS PluginData (pluginName TEXT, plugKey TEXT, plugValue TEXT, PRIMARY KEY(pluginName, plugKey))`
---
--- Copyright 2026 FreeRuneScape Contributors
--- SPDX-License-Identifier: Apache-2.0

--- Persistence scope: `"account"` (per-profile `Persistence.db`) or `"global"` (shared across profiles).
---@alias osrs.PersistenceScope "account" | "global"

--- Asynchronous SQLite result handle returned by low-level `Persistence.db` queries.
---@class osrs.SqlResult
local SqlResult = {}

--- Return all result rows as an array of key-value tables.
---@return table<integer, table<string, any>>
function SqlResult:getRows() end

--- Return true when the result set contains zero rows.
---@return boolean
function SqlResult:isEmpty() end

--- Return the column names in result order.
---@return string[]
function SqlResult:getColumns() end

--- Return true when the SQLite statement succeeded without error.
---@return boolean
function SqlResult:isSuccess() end

--- Return the SQLite error message string, or empty string on success.
---@return string
function SqlResult:getError() end

--- Transactional key-value handle passed into `osrs.Persistence.transaction(fn)`.
---@class osrs.PersistenceTx
local PersistenceTx = {}

--- Read a stored string value for `key` inside the active transaction.
---@param key string
---@return string|nil
function PersistenceTx:get(key) end

--- Upsert `(key, value)` inside the active transaction.
---@param key string
---@param value string
---@return boolean ok
function PersistenceTx:set(key, value) end

--- Delete `key` for the active plugin inside the active transaction.
---@param key string
---@return boolean deleted
function PersistenceTx:delete(key) end

--- List stored keys for the active plugin (optionally filtered by prefix).
---@param prefix? string
---@return string[]
function PersistenceTx:keys(prefix) end

--- Clean-room `Persistence.db` key-value storage namespace (`osrs.Persistence`).
---@class osrs.Persistence
local Persistence = {}

--- Read a plugin-scoped value by key from `Persistence.db`.
---@param key string Key name scoped to the active plugin.
---@param scope? osrs.PersistenceScope Storage scope (`"account"` default or `"global"`).
---@return string|nil value Stored string value, or `nil` if absent.
function Persistence.get(key, scope) end

--- Upsert a plugin-scoped `(key, value)` entry into `PluginData`.
---@param key string Key name scoped to the active plugin.
---@param value string UTF-8 string payload (e.g. JSON-encoded plugin settings).
---@param scope? osrs.PersistenceScope Storage scope (`"account"` default or `"global"`).
---@return boolean ok True if persisted.
function Persistence.set(key, value, scope) end

--- Delete a single plugin-scoped key from `PluginData`.
---@param key string Key name to remove.
---@param scope? osrs.PersistenceScope Storage scope (`"account"` default or `"global"`).
---@return boolean deleted True if a row was removed.
function Persistence.delete(key, scope) end

--- Return all keys belonging to the active plugin (optionally matching `prefix`).
---@param prefix? string Optional key prefix filter.
---@param scope? osrs.PersistenceScope Storage scope (`"account"` default or `"global"`).
---@return string[] keys Sorted list of matching keys.
function Persistence.keys(prefix, scope) end

--- Execute `fn(tx)` inside an atomic SQLite transaction (rolls back on error).
---@param fn fun(tx: osrs.PersistenceTx): any
---@param scope? osrs.PersistenceScope Storage scope (`"account"` default or `"global"`).
---@return boolean ok True if the transaction committed.
---@return any result Return value of `fn(tx)` or error message on rollback.
function Persistence.transaction(fn, scope) end

return {
    SqlResult = SqlResult,
    PersistenceTx = PersistenceTx,
    Persistence = Persistence,
}

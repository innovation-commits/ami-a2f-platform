#!/bin/sh
# Runs once when the Postgres container is first created. Passwords come from the container environment.
set -e
psql -v ON_ERROR_STOP=1 --username postgres <<SQL
CREATE ROLE a2f_owner LOGIN PASSWORD '${A2F_OWNER_PASSWORD:?}';
CREATE ROLE a2f_app LOGIN PASSWORD '${A2F_APP_PASSWORD:?}';
CREATE DATABASE a2f OWNER a2f_owner;
SQL

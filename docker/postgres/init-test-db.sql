-- Runs once, when the postgres volume is first initialised.
-- Tests use this database so they never touch dev data.
CREATE DATABASE hooseat_test;

@echo off
rem Start the project-local Neo4j (Community 2026.10.2) in the foreground.
rem The portable JDK and Neo4j live under .runtime\ (no admin rights, no Windows service).
rem Keep this window open while using the QA demo. Press Ctrl+C to stop Neo4j.
setlocal
set "JAVA_HOME=%~dp0.runtime\jdk\jdk-21.0.13.1+2"
if not exist "%JAVA_HOME%\bin\java.exe" (
    echo [ERROR] JDK not found: "%JAVA_HOME%"
    exit /b 1
)
set "NEO4J_HOME=%~dp0.runtime\neo4j\neo4j-community-2026.10.2"
if not exist "%NEO4J_HOME%\bin\neo4j.bat" (
    echo [ERROR] Neo4j not found: "%NEO4J_HOME%"
    exit /b 1
)
call "%NEO4J_HOME%\bin\neo4j.bat" console
exit /b %ERRORLEVEL%

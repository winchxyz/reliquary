// Reliquary desktop: a window over reliq. It runs reliq (in WSL on Windows, directly elsewhere), feeds it the answers
// the user typed (passphrases go to reliq's stdin and nowhere else), and streams its output back line by line. It
// holds no keys and makes no network calls of its own: everything is reliq's, and reliq's checks stay in force.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Serialize;
use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Command, Stdio};
use std::thread;
use tauri::{AppHandle, Emitter};

#[cfg(windows)]
use std::os::windows::process::CommandExt;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Serialize, Clone)]
struct Line {
    job: String,
    stream: &'static str,
    line: String,
}

#[derive(Serialize, Clone)]
struct Exit {
    job: String,
    code: i32,
}

#[derive(Serialize)]
struct Captured {
    code: i32,
    stdout: String,
    stderr: String,
}

// reliq with its arguments as separate argv entries: no shell parses the user's input.
fn reliq_command(args: &[String]) -> Command {
    #[cfg(windows)]
    {
        // bash -lc gives the login PATH (~/.local/bin); "$@" passes the arguments through untouched
        let mut c = Command::new("wsl.exe");
        c.args(["-e", "bash", "-lc", "exec reliq \"$@\"", "reliq"]);
        c.args(args);
        c.creation_flags(CREATE_NO_WINDOW);
        c
    }
    #[cfg(not(windows))]
    {
        let mut c = Command::new("sh");
        c.args(["-lc", "exec reliq \"$@\"", "reliq"]);
        c.args(args);
        c
    }
}

// A Windows path as WSL sees it (C:\a\b -> /mnt/c/a/b), for files the user picks; other paths unchanged.
#[tauri::command]
fn reliq_path(path: String) -> String {
    #[cfg(windows)]
    {
        let b = path.as_bytes();
        if b.len() > 2 && b[1] == b':' && (b[2] == b'\\' || b[2] == b'/') {
            let drive = (b[0] as char).to_ascii_lowercase();
            return format!("/mnt/{}/{}", drive, path[3..].replace('\\', "/"));
        }
    }
    path
}

// Runs reliq to the end and returns its output: for the quick, read-only commands (list --json, offers --json).
#[tauri::command]
async fn reliq_capture(args: Vec<String>) -> Result<Captured, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let out = reliq_command(&args)
            .stdin(Stdio::null())
            .output()
            .map_err(|e| format!("cannot start reliq: {e}"))?;
        Ok(Captured {
            code: out.status.code().unwrap_or(-1),
            stdout: String::from_utf8_lossy(&out.stdout).into_owned(),
            stderr: String::from_utf8_lossy(&out.stderr).into_owned(),
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

fn stream_lines(app: AppHandle, job: String, stream: &'static str, pipe: Box<dyn Read + Send>) -> thread::JoinHandle<()> {
    thread::spawn(move || {
        for line in BufReader::new(pipe).lines().map_while(Result::ok) {
            let _ = app.emit("reliq-line", Line { job: job.clone(), stream, line });
        }
    })
}

// Starts reliq, writes `input` (the answers, one per line) to its stdin and closes it, and streams every line it
// prints as a "reliq-line" event; "reliq-exit" once it has ended and its output is read. Returns once it started.
#[tauri::command]
fn reliq_run(app: AppHandle, job: String, args: Vec<String>, input: String) -> Result<(), String> {
    let mut child = reliq_command(&args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("cannot start reliq: {e}"))?;
    let mut stdin = child.stdin.take().ok_or("no stdin")?;
    thread::spawn(move || {
        let _ = stdin.write_all(input.as_bytes());
        // dropping stdin closes it: reliq refuses cleanly if it wants an answer that is not there
    });
    let out = stream_lines(app.clone(), job.clone(), "out", Box::new(child.stdout.take().ok_or("no stdout")?));
    let err = stream_lines(app.clone(), job.clone(), "err", Box::new(child.stderr.take().ok_or("no stderr")?));
    thread::spawn(move || {
        let code = child.wait().ok().and_then(|s| s.code()).unwrap_or(-1);
        let _ = out.join();
        let _ = err.join();
        let _ = app.emit("reliq-exit", Exit { job, code });
    });
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![reliq_run, reliq_capture, reliq_path])
        .run(tauri::generate_context!())
        .expect("error while running Reliquary");
}

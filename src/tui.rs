use std::env;
use std::io::{self, Write};
use std::os::unix::io::RawFd;

pub struct RawTerminal {
    fd: RawFd,
    orig: Option<libc::termios>,
}

impl RawTerminal {
    pub fn enter() -> io::Result<Self> {
        let fd = libc::STDIN_FILENO;
        let orig = unsafe {
            let mut t: libc::termios = std::mem::zeroed();
            if libc::tcgetattr(fd, &mut t) == 0 {
                let mut raw = t;
                raw.c_lflag &= !(libc::ICANON | libc::ECHO);
                raw.c_cc[libc::VMIN] = 0;
                raw.c_cc[libc::VTIME] = 0;
                let _ = libc::tcsetattr(fd, libc::TCSANOW, &raw);
                Some(t)
            } else {
                None
            }
        };
        let mut out = io::stdout();
        let _ = out.write_all(b"\x1b[?25l\x1b[2J\x1b[H");
        let _ = out.flush();
        Ok(Self { fd, orig })
    }

    pub fn size(&self) -> (usize, usize) {
        let mut ws: libc::winsize = unsafe { std::mem::zeroed() };
        let rc = unsafe { libc::ioctl(libc::STDOUT_FILENO, libc::TIOCGWINSZ, &mut ws) };
        if rc == 0 && ws.ws_col > 0 && ws.ws_row > 0 {
            (ws.ws_row as usize, ws.ws_col as usize)
        } else {
            (2, 80)
        }
    }

    pub fn supports_color(&self) -> bool {
        if env::var_os("NO_COLOR").is_some() {
            return false;
        }
        match env::var("TERM") {
            Ok(t) => t != "dumb" && !t.is_empty(),
            Err(_) => true,
        }
    }

    pub fn draw(&self, lines: &[String]) {
        let (rows, _) = self.size();
        let mut buf = String::with_capacity(512);
        buf.push_str("\x1b[H");
        for row in 0..rows {
            if let Some(line) = lines.get(row) {
                buf.push_str(line);
            }
            buf.push_str("\x1b[K");
            if row + 1 < rows {
                buf.push_str("\r\n");
            }
        }
        let mut out = io::stdout();
        let _ = out.write_all(buf.as_bytes());
        let _ = out.flush();
    }

    pub fn poll_key(&self, timeout_ms: i32) -> Option<u8> {
        let mut pfd = libc::pollfd {
            fd: self.fd,
            events: libc::POLLIN,
            revents: 0,
        };
        let rc = unsafe { libc::poll(&mut pfd, 1, timeout_ms) };
        if rc > 0 && (pfd.revents & libc::POLLIN != 0) {
            let mut b = [0u8; 1];
            let n = unsafe { libc::read(self.fd, b.as_mut_ptr() as *mut libc::c_void, 1) };
            if n == 1 {
                return Some(b[0]);
            }
        }
        None
    }
}

impl Drop for RawTerminal {
    fn drop(&mut self) {
        let mut out = io::stdout();
        let _ = out.write_all(b"\x1b[0m\x1b[?25h");
        let _ = out.flush();
        if let Some(orig) = self.orig {
            unsafe {
                let _ = libc::tcsetattr(self.fd, libc::TCSANOW, &orig);
            }
        }
    }
}

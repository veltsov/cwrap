import os, sys, fcntl
pid = sys.argv[1]
u = os.open(f"/proc/{pid}/ns/user", os.O_RDONLY)
outer = fcntl.ioctl(u, 0xb702); os.set_inheritable(outer, True)
os.execvp("nsenter", ["nsenter", f"--user=/proc/self/fd/{outer}", "-t", pid, "-m", "-p", "-i", "-u",
          "--preserve-credentials", "-r", "-w", "--",
          "nsenter", "-t", "1", "-U", "--preserve-credentials", "--"] + sys.argv[2:])

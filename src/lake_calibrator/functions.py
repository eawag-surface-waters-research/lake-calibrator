import os
import numpy as np
import traceback
import subprocess
import pandas as pd
from datetime import datetime, timezone, timedelta

SURFACE_MAX_DEPTH = 1.0      # surface RMSE: all observations between 0 and 1 m
BOTTOM_FRACTION = 0.1        # bottom RMSE: observations in the bottom 10 % of the typical profile depth
BOTTOM_MIN_THICKNESS = 0.5   # ... but at least the lowest 0.5 m


def surface_bottom_masks(profile, depth):
    """Boolean masks (surface, bottom) for observations given by their profile id (e.g. time) and depth (m, positive).

    Surface: all observations between 0 and SURFACE_MAX_DEPTH m.
    Bottom: all observations deeper than z_typ - max(BOTTOM_FRACTION * z_typ, BOTTOM_MIN_THICKNESS), where z_typ is the
    typical maximum depth of the profiles (median over profiles of the deepest observation). The typical profile depth is
    used instead of the maximum depth of the lake because many stations are not at the deepest point, and instead of the
    single deepest observation because a few unusually deep profiles would otherwise define the bottom alone."""
    depth = np.abs(np.asarray(depth, dtype=float))
    profile_max = pd.Series(depth).groupby(np.asarray(profile)).max()
    z_typ = float(profile_max.median()) if len(profile_max) else np.nan
    surface = depth <= SURFACE_MAX_DEPTH
    bottom = depth >= z_typ - max(BOTTOM_FRACTION * z_typ, BOTTOM_MIN_THICKNESS)
    return surface, bottom


def run_subprocess(command, debug=False, cwd=None):
    process = subprocess.Popen(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd)
    while True:
        output = process.stdout.readline()
        if output == '' and process.poll() is not None:
            break
        if output and debug:
            print(output.strip())
    stderr = process.communicate()[1]
    if stderr and debug:
        print(stderr.strip())
    if process.returncode != 0:
        error_message = f"Command failed with return code {process.returncode}\n"
        error_message += f"Command: {command}\n"
        error_message += f"Standard Error: {stderr}\n"
        raise RuntimeError(error_message)

def parse_observation_file(file, start, end, max_depth=False):
    df = pd.read_csv(file)
    df['time'] = pd.to_datetime(df['time'], utc=True, format='ISO8601')
    df['time'] = df['time'].dt.round('min')
    df = df.drop_duplicates()
    df = df.set_index('time')
    df = df.sort_index()
    df = df.loc[start:end]
    df["depth"] = df['depth'].abs()
    if max_depth:
        df = df[df['depth'] <= max_depth]
    df = df.dropna(subset=["depth", "value", "weight"])
    if len(df) == 0:
        raise ValueError("No valid observations available")
    return df

def datetime_from_days(days, year):
    reference_date = datetime(year, 1, 1, tzinfo=timezone.utc)
    return reference_date + timedelta(days=days)

def days_since_year(date, year):
    reference_date = datetime(year, 1, 1, tzinfo=timezone.utc)
    delta = date - reference_date
    return delta.total_seconds() / 86400.0

def list_from_selection(selection):
    if isinstance(selection, pd.Series):
        return selection.values
    else:
        return [selection]

def read_observation_data(calibration_options, observations, start_date, end_date, max_depth):
    times = []
    depths = []
    for objective_variable in calibration_options["objective_variables"]:
        obs_ids = [i for i in range(len(observations)) if observations[i]["parameter"] == objective_variable]
        if len(obs_ids) != 1:
            raise ValueError("Cannot find {} observations to calculate residuals".format(objective_variable))
        obs = observations[obs_ids[0]]
        start = max(start_date, datetime.fromisoformat(obs["start"]))
        end = min(end_date, datetime.fromisoformat(obs["end"]))
        df = parse_observation_file(obs["file"], start, end, max_depth=max_depth)
        times.extend(df.index.tolist())
        depths.extend([d for d in df["depth"].tolist() if not np.isnan(d)])
        observations[obs_ids[0]]["df"] = df
    times = sorted(set(times))
    depths = sorted(set(depths))
    if len(depths) == 1:
        print("WARNING: Only one depth in observations, only outputting a single depth can lead to unintended model outputs. Adding additional depth that is not calibrated on.")
        if depths[0] == 0:
            depths.append(1.0)
        else:
            depths.insert(0, depths[0]/2)
    return times, depths, observations

class Logger(object):
    def __init__(self, path=False, time=True):
        if path != False:
            if os.path.exists(os.path.dirname(path)):
                if time:
                    self.path = "{}/{}.log".format(path.split(".")[0], datetime.now().strftime("%Y%m%d_%H%M%S"))
                else:
                    self.path = "{}/log.log".format(path.split(".")[0])
            else:
                print("\033[93mUnable to find log folder: {}. Logs will be printed but not saved.\033[0m".format(
                    os.path.dirname(path)))
                self.path = False
        else:
            self.path = False
        self.stage = 1

    def info(self, string, indent=0, time=True):
        if time:
            out = datetime.now().strftime("%H:%M:%S") + (" " * 3 * (indent + 1)) + string
        else:
            out = (" " * 3 * (indent)) + string
        print(out)
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")

    def initialise(self, string):
        out = "****** " + string + " " + datetime.now().strftime("%H:%M:%S %d.%m.%Y") + " ******"
        print('\033[1m' + out + '\033[0m')
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")

    def inputs(self, title, args):
        self.info("______ {} ______".format(title), time=False)
        for key in args.keys():
            if "password" not in key:
                self.info("{}: {}".format(key, args[key]), time=False)
            else:
                self.info("{}: {}".format(key, "*************"), time=False)
        self.info("_______{}_______".format("_" * len(title)), time=False)

    def begin_stage(self, string):
        self.newline()
        out = datetime.now().strftime("%H:%M:%S") + "   Stage {}: ".format(self.stage) + string
        self.stage = self.stage + 1
        print(out)
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")
        return self.stage - 1

    def end_stage(self):
        out = datetime.now().strftime("%H:%M:%S") + "   Stage {}: Completed.".format(self.stage - 1)
        print(out)
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")

    def warning(self, string, indent=0):
        out = datetime.now().strftime("%H:%M:%S") + (" " * 3 * (indent + 1)) + "WARNING: " + string
        print('\033[93m' + out + '\033[0m')
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")

    def error(self):
        out = datetime.now().strftime("%H:%M:%S") + "   ERROR: Script failed on stage {}".format(self.stage - 1)
        print('\033[91m' + out + '\033[0m')
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")
                file.write("\n")
                traceback.print_exc(file=file)

    def end(self, string):
        out = "****** " + string + " ******"
        print('\033[92m' + out + '\033[0m')
        if self.path:
            with open(self.path, "a") as file:
                file.write(out + "\n")

    def subprocess(self, process, error=""):
        failed = False
        while True:
            output = process.stdout.readline()
            out = output.strip()
            print(out)
            if error != "" and error in out:
                failed = True
            if self.path:
                with open(self.path, "a") as file:
                    file.write(out + "\n")
            return_code = process.poll()
            if return_code is not None:
                for output in process.stdout.readlines():
                    out = output.strip()
                    print(out)
                    if self.path:
                        with open(self.path, "a") as file:
                            file.write(out + "\n")
                break
        return failed

    def newline(self):
        print("")
        if self.path:
            with open(self.path, "a") as file:
                file.write("\n")


def verify_args(args):
    args_properties = {
        "simulation_folder": verify_folder,
        "calibration_folder": no_verify,
        "observations": no_verify,
        "simulation": no_verify,
        "execute": no_verify,
        "parameters": no_verify,
        "calibration_framework": no_verify,
        "calibration_options": no_verify
    }
    for arg in args_properties.keys():
        if arg not in args:
            raise ValueError("Argument {} required in arguments file.".format(arg))
        try:
            args_properties[arg](args[arg])
        except Exception as e:
            raise ValueError("Invalid argument for {}, {}".format(arg, e))

def verify_file(value):
    if os.path.isfile(value):
        return os.path.abspath(value)
    else:
        raise ValueError("Argument file not found at {}".format(os.path.abspath(value)))

def verify_folder(value):
    if not (os.path.exists(value) and os.path.isdir(value)):
        raise ValueError("Folder doesnt exist".format(os.path.abspath(value)))

def verify_bool(value):
    if not isinstance(value, bool):
        raise ValueError("{} is not a valid bool.".format(value))

def no_verify(value):
    x = None
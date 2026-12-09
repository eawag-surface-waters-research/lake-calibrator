import os
import json
import time
import shutil
import socket
import platform
import subprocess

import numpy as np
import pandas as pd
from datetime import datetime
from dateutil.relativedelta import relativedelta

from .functions import run_subprocess, read_observation_data, list_from_selection, datetime_from_days, days_since_year
from .simstrat import set_simstrat_outputs, simstrat_max_depth

def pest_calibrate(args, log):
    log.info("Calibrating {} with PEST".format(args["simulation"]))
    if "docker_host_calibration_folder" not in args:
        args["docker_host_calibration_folder"] = os.path.abspath(args["calibration_folder"])
    observations = pest_input_files(args, log)
    if "run" in args["calibration_options"] and not args["calibration_options"]["run"]:
        log.info("Not running PEST, existing after producing inputs.")
        return {}
    log.info("Running PEST")
    if "Calibration.par" not in args["execute"]:
        raise ValueError('Execute command in argument file should contain "Calibration.par" NOT the name of your par file.')
    if "cmaes" in args["calibration_options"]:
        cmaes_phase(args, log)
    if "docker" in args["calibration_options"] and not args["calibration_options"]["docker"]:
        pest_local(args["calibration_options"], args["calibration_folder"], args["execute"])
    else:
        pest_docker(args, log)
    log.info("PEST completed, reading output files.")
    result = pest_output_files(args["calibration_folder"], args["calibration_options"]["objective_variables"])
    result["observations"] = observations
    return result

def pest_docker(args, log, cmaes_port=None):
    """Run PEST (or with cmaes_port: CMA-ES, reading its settings from cmaes.in) in the PEST docker image."""
    options = args["calibration_options"]
    image = options.get("docker_image", DOCKER_IMAGE)
    cmd = ("docker run -v /var/run/docker.sock:/var/run/docker.sock -v {}:/pest/calibrate --rm "
           "{} -f pest -a {} -p {}".format(args["docker_host_calibration_folder"], image, options["agents"],
                                           options["port"] if cmaes_port is None else cmaes_port))
    if cmaes_port is not None:
        cmd += " -m cmaes"
    log.info(cmd, indent=1)
    debug = "debug" in options and options["debug"]
    run_subprocess(cmd, debug=debug)


def pest_input_files(args, log):
    log.info("Copying model input files", indent=1)
    input_folder = os.path.join(args["calibration_folder"], "inputs")
    copy_model_inputs(input_folder, args["simulation_folder"])

    log.info("Creating PEST .tpl file", indent=1)
    config = write_pest_tpl_file(args["calibration_folder"], args["simulation_folder"], args["parameters"], args["simulation"])

    if args["simulation"] == "simstrat":
        if "burn_in_days" in args["calibration_options"]:
            log.info('Using burn in period of {} days'.format(args["calibration_options"]["burn_in_days"]), indent=2)
            start_date = datetime_from_days(config["Simulation"]["Start d"], config["Simulation"]["Reference year"]) + relativedelta(days=args["calibration_options"]["burn_in_days"])
        else:
            log.info('"burn_in_days" not defined in calibration_options, using default of 365 days', indent=2)
            start_date = datetime_from_days(config["Simulation"]["Start d"], config["Simulation"]["Reference year"]) + relativedelta(years=1)
        end_date = datetime_from_days(config["Simulation"]["End d"], config["Simulation"]["Reference year"])
        max_depth = simstrat_max_depth(args["simulation_folder"], config["Input"]["Morphology"])
    else:
        raise ValueError("Input files not implemented for {}".format(args["simulation"]))

    log.info("Reading observation data", indent=1)
    times, depths, observations = read_observation_data(args["calibration_options"], args["observations"], start_date, end_date, max_depth)

    log.info("Creating PEST run file", indent=1)
    run_file = write_pest_run_file(args["calibration_folder"], args["docker_host_calibration_folder"], args["execute"], args["calibration_options"])

    if args["simulation"] == "simstrat":
        if times[-1] + relativedelta(days=1) < end_date:
            log.info("Editing PEST .tpl file to stop simulation at last observation", indent=1)
            overwrite_simstrat_tpl(args["calibration_folder"], times[-1], config["Simulation"]["Reference year"])
        log.info("Setting Simstrat output files", indent=1)
        set_simstrat_outputs(input_folder, times, depths, config["Simulation"]["Reference year"])

    log.info("Creating PEST .ins files", indent=1)
    combined_observations = write_pest_ins_file(args["calibration_folder"], args["calibration_options"], args["simulation"], observations, times, depths)

    log.info("Creating PEST .pst file", indent=1)
    write_pest_pst_file(args["calibration_folder"], args["simulation_folder"], args["parameters"], args["simulation"], args["calibration_options"], combined_observations, run_file)

    observations_summary = {}
    for obv in observations:
        observations_summary[obv["parameter"]] = {"times": len(set(obv["df"].index)), "depths": len(set(obv["df"]["depth"])), "total": len(obv["df"])}
    return observations_summary

def copy_model_inputs(output_folder, simulation_folder):
    os.makedirs(output_folder)
    for item in os.listdir(simulation_folder):
        file = os.path.join(simulation_folder, item)
        if file.lower().endswith(".par"):
            continue
        if os.path.isfile(file):
            shutil.copy2(file, output_folder)
        elif item != "Results":
            shutil.copytree(file, os.path.join(output_folder, item))

def write_pest_run_file(calibration_folder, docker_host_calibration_folder, execute, calibration_options):
    if "docker" in calibration_options and not calibration_options["docker"]:
        if platform.system() != 'Linux':
            return "run.bat"
    else:
        with open(os.path.join(calibration_folder, "run.sh"), 'w') as file:
            file.write('#!/bin/bash\n')
            file.write('dir="$(dirname "$(realpath "$0")")"\n')
            file.write('folder=$(basename "$(dirname "$(realpath "$0")")")\n')
            file.write('cp -r "/pest/calibrate/inputs"/* "$dir"/\n')
            file.write(execute.format(calibration_folder=docker_host_calibration_folder + "/$folder") + "\n")
            file.write('echo "Run Complete"')
        os.chmod(os.path.join(calibration_folder, "run.sh"), 0o755)
    return "./run.sh"

def write_pest_pst_file(calibration_folder, simulation_folder, parameters, simulation, calibration_options, combined_observations, run_file):
    if simulation == "simstrat":
        file_dict = {
            "temperature": "Results/T_out.dat"
        }
        par_file = "Calibration.par"

    svd = calibration_options.get("svd")
    regularization = calibration_options.get("regularization")
    if regularization is not None:
        regularization = check_regularization(regularization, calibration_options)
    n_prior = len(parameters) if regularization is not None else 0
    n_groups = len(calibration_options["objective_variables"]) + (1 if regularization is not None else 0)

    with open(os.path.join(calibration_folder, "pest.pst"), 'w') as file:
        file.write('pcf\n')
        file.write('* control data\n')
        file.write('norestart {}\n'.format("regularisation" if regularization is not None else "estimation"))
        file.write('%d %d 1 %d %d\n' % (len(parameters), len(combined_observations), n_prior, n_groups))
        file.write('1 %d single nopoint 1 0 0\n' % len(calibration_options["objective_variables"]))
        file.write('5.0 2.0 0.3 0.01 10 run_abandon_fac=1.5\n')
        file.write('5.0 5.0 0.001\n')
        file.write('0.1\n')
        file.write('20 0.005 4 3 0.01 3\n')
        file.write('0 0 0\n')
        if svd is not None:
            # Truncated SVD: only parameter combinations that are informed by the observations are adjusted
            file.write('* singular value decomposition\n')
            file.write('1\n')
            file.write('{} {}\n'.format(svd.get("maxsing", len(parameters)), svd.get("eigthresh", 5e-7)))
            file.write('0\n')
        file.write('* parameter groups\n')
        file.write(' fit\trelative\t0.01\t0.00001\tswitch\t2.0\tparabolic\n')
        file.write('* parameter data\n')
        for parameter in parameters:
            adjust = "factor"
            if "adjust" in parameter:
                adjust = parameter["adjust"]
            transform = parameter.get("transform", "none")
            if transform not in ("none", "log"):
                raise ValueError('Parameter "transform" must be "none" or "log", not "{}".'.format(transform))
            if transform == "log":
                adjust = "factor"  # PEST: log-transformed parameters must be factor-limited
            file.write('%6s\t%s\t%s\t%10.4e\t%10.4e\t%10.4e\t%4s\t1.0\t0.0\t1\n' % (
            parameter["name"], transform, adjust, parameter["initial"], parameter["min"], parameter["max"], "fit"))
        file.write('* observation groups\n')
        for objective_variable in calibration_options["objective_variables"]:
            file.write('{}\n'.format(objective_variable))
        if regularization is not None:
            file.write('{}\n'.format(REGULARIZATION_GROUP))
        file.write('* observation data\n')
        for index, row in combined_observations.iterrows():
            file.write('%-12s\t%12.4e\t%f\t%s\n' % (row["id"], row["value"], row["weight"], row["group"]))
        file.write('* model command line\n')
        file.write("{}\n".format(run_file))
        file.write('* model input/output\n')
        file.write('pest.tpl	{}\n'.format(par_file))
        for objective_variable in calibration_options["objective_variables"]:
            if objective_variable not in file_dict:
                raise ValueError("{} not defined in file dictionary.".format(objective_variable))
            file.write('{}.ins	{}\n'.format(objective_variable, file_dict[objective_variable]))
        file.write('* prior information\n')
        if regularization is not None:
            for i, parameter in enumerate(parameters):
                file.write(preferred_value_equation(i, parameter) + '\n')
            file.write('* regularisation\n')
            file.write(regularisation_lines(regularization))

REGULARIZATION_GROUP = "regulpref"
REGULARIZATION_DEFAULTS = {"phimaccept_factor": 1.05, "wfinit": 1.0, "wfmin": 1.0e-10, "wfmax": 1.0e10, "wffac": 1.3,
                           "wftol": 0.01, "iregadj": 1, "regcontinue": True}


def check_regularization(regularization, calibration_options):
    regularization = dict(REGULARIZATION_DEFAULTS, **regularization)
    if "phimlim" not in regularization and "phimlim_factor" not in regularization:
        raise ValueError('"regularization" needs "phimlim" (target measurement objective function) or "phimlim_factor" '
                         '(target relative to the best objective function found by CMA-ES).')
    if "phimlim" not in regularization and "cmaes" not in calibration_options:
        raise ValueError('"phimlim_factor" in "regularization" needs the CMA-ES phase ("cmaes" in calibration_options); '
                         'without CMA-ES give "phimlim".')
    return regularization


def regularisation_lines(regularization, phimlim=None):
    """* regularisation section. Before the CMA-ES phase phimlim may still be unknown (phimlim_factor): placeholder 1."""
    if phimlim is None:
        phimlim = regularization.get("phimlim", 1.0)
    lines = "{:.6e} {:.6e}".format(phimlim, regularization["phimaccept_factor"] * phimlim)
    if "fracphim" in regularization:
        lines += " {}".format(regularization["fracphim"])
    lines += "\n{} {} {}".format(regularization["wfinit"], regularization["wfmin"], regularization["wfmax"])
    # REGCONTINUE: without it PEST stops at once if the starting fit is already better than phimaccept, which is
    # always the case after CMA-ES with phimlim_factor > 1 (no regularisation would happen).
    lines += " continue\n" if regularization["regcontinue"] else "\n"
    lines += "{} {} {}\n".format(regularization["wffac"], regularization["wftol"], regularization["iregadj"])
    return lines


def preferred_value_equation(i, parameter):
    """Tikhonov preferred-value equation: parameter = preferred value (default: initial value), weight 1 / standard
    deviation (default: a quarter of the parameter range, in log10 space for log-transformed parameters). PEST adjusts
    the overall weight of the regularisation group so that the measurement objective function reaches phimlim."""
    preferred = parameter.get("preferred", parameter["initial"])
    if parameter.get("transform", "none") == "log":
        sd = parameter.get("preferred_sd", (np.log10(parameter["max"]) - np.log10(parameter["min"])) / 4)
        return 'pi{}\t1.0 * log({}) = {:.8e}\t{:.8e}\t{}'.format(i + 1, parameter["name"], np.log10(preferred), 1 / sd,
                                                                   REGULARIZATION_GROUP)
    sd = parameter.get("preferred_sd", (parameter["max"] - parameter["min"]) / 4)
    return 'pi{}\t1.0 * {} = {:.8e}\t{:.8e}\t{}'.format(i + 1, parameter["name"], preferred, 1 / sd, REGULARIZATION_GROUP)


def estimation_pst(lines):
    """Copy of pest.pst lines in estimation mode without SVD, prior information and regularisation (for CMA-ES)."""
    out, skip = [], False
    for line in lines:
        if line.startswith("*"):
            skip = line.strip() in ("* singular value decomposition", "* regularisation")
            if not skip:
                out.append(line)
            continue
        if skip or (out and out[-1] == "* prior information"):
            continue
        out.append(line)
    i = out.index("* control data")
    out[i + 1] = out[i + 1].replace("regularisation", "estimation")
    c = out[i + 2].split()
    if len(c) >= 5 and int(c[3]) > 0:
        c[3] = "0"
        c[4] = str(int(c[4]) - 1)
        out[i + 2] = " ".join(c)
    j = out.index("* observation groups") + 1
    out = [line for k, line in enumerate(out) if not (k >= j and line.strip() == REGULARIZATION_GROUP)]
    return out


def write_pest_tpl_file(calibration_folder, simulation_folder, parameters, simulation):
    if simulation == "simstrat":
        par_files = [file for file in os.listdir(simulation_folder) if file.endswith(".par")]
        if len(par_files) != 1:
            raise ValueError("Only 1 PAR file permitted in simulation folder ({} detected)".format(len(par_files)))
        if par_files[0] == "Calibration.par":
            raise ValueError("PAR file must not be called Calibration.par, this will cause PEST to fail.")
        with open(os.path.join(simulation_folder, par_files[0]), 'r') as file:
            config = json.load(file)
        for parameter in parameters:
            config["ModelParameters"][parameter["name"]] = '$$%10s$$' % parameter["name"]

        config["Output"]["Depths"] = "z_out.dat"
        config["Output"]["Times"] = "t_out.dat"
        config["Output"]["Path"] = "Results"
        config["Output"]["All"] = False

        config["Simulation"]["DisplaySimulation"] = 0
        config["Simulation"]["Continue from last snapshot"] = False
        config["Simulation"]["Show progress bar"] = False
        config["Simulation"]["Save text restart"] = False
        config["Simulation"]["Use text restart"] = False

        config_text = json.dumps(config)
        config_text = config_text.replace('$$"', '#"').replace('"$$', '"#')
        config_text = config_text.replace('}', '\n}').replace(', ', ',\n').replace('{', '{\n')
    else:
        raise ValueError("write_pest_tpl_file not implemented for simulation: {}".format(simulation))
    with open(os.path.join(calibration_folder, "pest.tpl"), 'w') as file:
        file.write('ptf #\n')
        file.write(config_text)
    return config

def overwrite_simstrat_tpl(calibration_folder, end_date, reference_year):
    with open(os.path.join(calibration_folder, "pest.tpl"), 'r') as file:
        lines = file.readlines()
    modified_lines = []
    for line in lines:
        if "End d" in line:
            new_line = f'"End d": {days_since_year(end_date + relativedelta(days=1), reference_year)},\n'
            modified_lines.append(new_line)
        else:
            modified_lines.append(line)

    with open(os.path.join(calibration_folder, "pest.tpl"), 'w') as file:
        file.writelines(modified_lines)


def write_pest_ins_file(calibration_folder, calibration_options, simulation, observations, times, depths):
    combined_observations = []
    depths_desc = sorted(depths, reverse=True)
    for objective_variable in calibration_options["objective_variables"]:
        obs_ids = [i for i in range(len(observations)) if observations[i]["parameter"] == objective_variable]
        if len(obs_ids) != 1:
            raise ValueError("Cannot find {} observations to calculate residuals".format(objective_variable))
        df = observations[obs_ids[0]]["df"]
        with open(os.path.join(calibration_folder, "{}.ins".format(objective_variable)), 'w') as file:
            file.write('pif @\n')
            if simulation == "simstrat":
                file.write('l1\n')
                for i, t in enumerate(times):
                    if t in df.index:
                        strf = 'l1'
                        df_t = df.loc[t]
                        for j, d in enumerate(depths_desc):
                            if d in list_from_selection(df_t['depth']):
                                if isinstance(df_t, pd.DataFrame):
                                    row = df_t[df_t['depth'] == d].iloc[0]
                                else:
                                    row = df_t
                                strf = strf + ' @,@ !%s_%d_%d!' % (objective_variable[0], i, j)
                                combined_observations.append({
                                    'id': f"{objective_variable[0]}_{i}_{j}",
                                    'value': row["value"],
                                    'weight': row["weight"],
                                    'group': objective_variable
                                })
                            else:
                                strf = strf + ' @,@'
                        if len(strf) > 2000:
                            raise ValueError("Instruction file .ins: line exceeds 2000 characters - reduce the number of depths in the observations file.")
                        file.write(strf + '\n')
            else:
                raise ValueError("write_pest_ins_file not implemented for simulation: {}".format(simulation))
    combined_observations = pd.DataFrame(combined_observations, columns=['id', 'value', 'weight', 'group'])
    return combined_observations


def weighted_rms(g):
    return np.sqrt(g["Residual2*Weight"].sum() / g["Weight"].sum())


def pest_output_files(calibration_folder, objective_variables):
    if not os.path.exists(os.path.join(calibration_folder, "pest.par")):
        raise ValueError("PEST failed to complete, run in debug mode to see log for more details.")
    df = pd.read_csv(os.path.join(calibration_folder, "pest.par"), skiprows=1, header=None, sep=r'\s+')
    dfe = pd.read_csv(os.path.join(calibration_folder, "pest.res"), sep=r'\s+')
    dfe = dfe[~dfe["Group"].astype(str).str.lower().str.startswith("regul")].copy()  # prior information equations
    dfe["Residual2*Weight"] = dfe["Weight"] * dfe["Residual"] ** 2
    dfe["depth_id"] = dfe['Name'].str.split('_').str[-1].astype(int)
    dfb = dfe[dfe['depth_id'] == dfe['depth_id'].min()]
    dfs = dfe[dfe['depth_id'] == dfe['depth_id'].max()]
    overall = (dfe['Residual2*Weight'].sum() / dfe["Weight"].sum()) ** 0.5
    bottom = (dfb['Residual2*Weight'].sum() / dfb["Weight"].sum()) ** 0.5
    surface = (dfs['Residual2*Weight'].sum() / dfs["Weight"].sum()) ** 0.5

    out = {
        "parameters": dict(zip(df.iloc[:, 0], df.iloc[:, 1])),
        "error": {
            "overall": overall,
            "surface": surface,
            "bottom": bottom,
            "by_depth": {}
        }
    }

    for objective_variable in objective_variables:
        if objective_variable == "temperature":
            try:
                dfd = dfe.groupby("depth_id").apply(
                    lambda g: pd.Series({
                        "rmse": weighted_rms(g),
                        "count": len(g)
                    }),
                    include_groups=False,
                ).reset_index()
                depths = np.abs(np.loadtxt(
                    os.path.join(calibration_folder, "inputs", "z_out.dat"), skiprows=1
                ))
                depths_desc = np.sort(depths)[::-1]
                dfd["depth"] = depths_desc[dfd["depth_id"].astype(int).to_numpy()]
                dfd["rmse"] = dfd["rmse"].round(2)
                dfd = dfd.sort_values("depth").reset_index(drop=True)
                dfd = dfd[["depth", "rmse", "count"]]
                out["error"]["by_depth"]["temperature"] = dfd.to_dict(orient='list')
            except Exception as e:
                print("Failed to extract RMSE error per depth for {}: {}".format(objective_variable, e))
        else:
            print("RMSE per depth not implemented for {}".format(objective_variable))

    return out

def pest_local_cleanup():
    if platform.system() == 'Linux':
        try:
            process_list = subprocess.check_output(['ps', '-e', '-o', 'pid,comm'], universal_newlines=True).splitlines()[1:]
        except subprocess.CalledProcessError:
            process_list = []
        for process in process_list:
            try:
                process_id, process_name = process.split(None, 1)
                if "pest_hp" in process_name or "agent_hp" in process_name or "cmaes_hp" in process_name:
                    os.kill(int(process_id), 9)
                    print(f"Killed {process_name} process with PID {process_id}")
                    time.sleep(1)
            except (ValueError, PermissionError, ProcessLookupError):
                continue
    else:
        os.system('taskkill /F /IM pest_hp.exe /T 2>nul')
        os.system('taskkill /F /IM cmaes_hp.exe /T 2>nul')

DOCKER_IMAGE = "eawag/pest_hp:18.0.0"
CMAES_DEFAULTS = {"population": 12, "max_generations": 30, "stop_relative": 0.005, "stop_generations": 3, "seed": 1}


def cmaes_phase(args, log):
    """Global search with CMA-ES (CMAES_HP of the PEST suite) before PEST.

    CMAES_HP runs on the same pest.pst and agents as PEST. It stops when the best objective function improved by less
    than stop_relative over stop_generations generations (or after max_generations). The initial values in pest.pst are
    then replaced by the best parameters found, so that PEST refines them locally. The CMA-ES output files are moved to
    the cmaes/ subfolder of the calibration folder.

    CMAES_HP asks its settings interactively; they are written to cmaes.in in the calibration folder and passed on
    stdin. Docker: the image is started with the additional option "-m cmaes" and must then run
    cmaes_hp <case> /H :<port> < /pest/calibrate/cmaes.in as master (agents as for PEST)."""
    calibration_options = args["calibration_options"]
    calibration_folder = os.path.abspath(args["calibration_folder"])
    local = "docker" in calibration_options and not calibration_options["docker"]
    options = dict(CMAES_DEFAULTS, **calibration_options["cmaes"])
    if local and "executable" not in options:
        raise ValueError('"cmaes" in calibration_options needs "executable" (path of cmaes_hp) with "docker": false.')
    # Own port: after CMAES_HP has finished, its port can still be in TIME_WAIT and PEST_HP could not bind it
    port = options.get("port", calibration_options["port"] + 1)
    # Answers in the order CMAES_HP asks: population size, number of parents (default), recombination weights
    # (default), random seed, covariance matrix file (no), SVD hybridisation (no), forgive model run failures (yes),
    # termination: relative objective function improvement / number of generations, relative parameter change /
    # number of generations, relative objective function spread / number of generations, maximum number of
    # generations, run the initial parameters (yes)
    answers = [options["population"], "", "", options["seed"], "n", "n", "y",
               options["stop_relative"], options["stop_generations"], 0.001, 3, 0.001, 3,
               options["max_generations"], "y"]
    answers = "\n".join(str(a) for a in answers) + "\n"
    with open(os.path.join(calibration_folder, "cmaes.in"), "w") as file:
        file.write(answers)
    log.info("Running CMA-ES (population {}, at most {} generations, port {})".format(
        options["population"], options["max_generations"], port))
    keep = os.path.join(calibration_folder, "cmaes")
    if os.path.exists(keep):
        shutil.rmtree(keep)
    # CMAES_HP only runs in estimation mode: with regularisation it gets a copy of pest.pst without the regularisation
    # (it searches the best fit), the full pest.pst is restored for PEST afterwards
    pst = os.path.join(calibration_folder, "pest.pst")
    with open(pst) as file:
        full_pst = file.read()
    regularized = "regularisation" in full_pst.split("\n")[2]
    if regularized:
        with open(pst, "w") as file:
            file.write("\n".join(estimation_pst(full_pst.split("\n"))))
    if local:
        pest_local(calibration_options, calibration_folder, args["execute"], master=options["executable"], port=port,
                   master_input=answers)
    else:
        try:
            pest_docker(args, log, cmaes_port=port)
        except RuntimeError as e:
            raise RuntimeError("CMA-ES in docker failed. The PEST image ({}) must support the option -m cmaes "
                               "(cmaes_hp as master, settings from cmaes.in).\n{}".format(
                                   calibration_options.get("docker_image", DOCKER_IMAGE), e))
    os.makedirs(keep)
    for file in os.listdir(calibration_folder):
        if file.startswith("pest.") and not file.endswith((".pst", ".tpl", ".ins")):
            shutil.move(os.path.join(calibration_folder, file), os.path.join(keep, file))
    if regularized:
        shutil.copy(pst, os.path.join(keep, "pest.pst"))
        with open(pst, "w") as file:
            file.write(full_pst)
    if not os.path.exists(os.path.join(keep, "pest.par")):
        raise ValueError("CMA-ES failed to complete, see cmaes/pest.rec in the calibration folder.")
    best = {}
    with open(os.path.join(keep, "pest.par")) as file:
        for line in file.read().splitlines()[1:]:
            cols = line.split()
            if len(cols) >= 2:
                best[cols[0]] = float(cols[1])
    with open(pst) as file:
        lines = file.read().split("\n")
    i = lines.index("* parameter data") + 1
    while not lines[i].startswith("*"):
        cols = lines[i].split("\t")
        name = cols[0].strip()
        if name in best and cols[1] != "fixed":
            cols[3] = repr(min(max(best[name], float(cols[4])), float(cols[5])))
        lines[i] = "\t".join(cols)
        i += 1
    regularization = calibration_options.get("regularization")
    if regularized and regularization is not None and "phimlim" not in regularization:
        # Target of the regularisation: phimlim_factor x best objective function of CMA-ES
        best_phi = cmaes_best_phi(os.path.join(keep, "pest.rec"))
        phimlim = regularization["phimlim_factor"] * best_phi
        i = lines.index("* regularisation")
        lines[i + 1:i + 4] = regularisation_lines(check_regularization(regularization, calibration_options), phimlim).rstrip("\n").split("\n")
        log.info("Regularisation target phimlim = {:.4g} ({} x best CMA-ES phi {:.4g})".format(
            phimlim, regularization["phimlim_factor"], best_phi), indent=1)
    with open(pst, "w") as file:
        file.write("\n".join(lines))
    log.info("CMA-ES best parameters: " + ", ".join("{}={:.4g}".format(k, v) for k, v in best.items()), indent=1)


def cmaes_best_phi(record_file):
    import re
    with open(record_file) as file:
        text = file.read()
    values = [float(v) for v in re.findall(r"(?:Lowest objective function so far|Lowest\s+phi this iteration)\s*=\s*(\S+)", text)]
    if not values:
        raise ValueError("No objective function found in the CMA-ES record {}".format(record_file))
    return min(values)


def pest_local(calibration_options, calibration_folder, execute, master=None, port=None, master_input=None):
    """Run a PEST master (default local_compilation_pest) and the agents locally. master/port/master_input: other
    master executable (e.g. cmaes_hp), port and the answers it expects on stdin."""
    if "local_compilation_pest" not in calibration_options:
        raise ValueError("local_compilation_pest must be defined in calibration_options to run PEST without docker")
    if "local_compilation_agent" not in calibration_options:
        raise ValueError("local_compilation_agent must be defined in calibration_options to run PEST without docker")
    pest_local_cleanup()
    proc = []
    ip_address = socket.gethostbyname(socket.gethostname())
    calibration_folder = os.path.abspath(calibration_folder)
    if master is None:
        master = calibration_options["local_compilation_pest"]
    if port is None:
        port = calibration_options["port"]
    cmd = [master, "pest.pst", "/h", ":{}".format(port)]
    if master_input is None:
        p = subprocess.Popen(cmd, cwd=calibration_folder)
    else:
        p = subprocess.Popen(cmd, cwd=calibration_folder, stdin=subprocess.PIPE, text=True)
        p.stdin.write(master_input)
        p.stdin.close()
    proc.append(p)
    for i in range(calibration_options["agents"]):
        agent_dir = os.path.join(calibration_folder, f"agent{i}")
        os.makedirs(agent_dir, exist_ok=True)
        for file in os.listdir(calibration_folder):
            if file.endswith((".pst", ".tpl", ".ins", ".sh")):
                try:
                    shutil.copy(os.path.join(calibration_folder, file), agent_dir)
                except FileNotFoundError:
                    continue
        if platform.system() == 'Linux':
            with open(os.path.join(agent_dir, "run.sh"), 'w') as file:
                file.write('#!/bin/bash\n')
                file.write('cp -r "{}"/* "{}"/\n'.format(os.path.join(calibration_folder, "inputs"), agent_dir))
                file.write(execute.format(calibration_folder=agent_dir))
            os.chmod(os.path.join(agent_dir, "run.sh"), 0o755)
        else:
            with open(os.path.join(agent_dir, "run.bat"), 'w') as file:
                file.write(
                    'xcopy "{}" "{}" /E /I /Y\n'.format(os.path.join(calibration_folder, "inputs", "*"), agent_dir))
                file.write(execute.format(calibration_folder=agent_dir))
        cmd = [calibration_options["local_compilation_agent"], "pest.pst", "/h", "{}:{}".format(ip_address, port)]
        p = subprocess.Popen(cmd, cwd=agent_dir)
        proc.append(p)
    for p in proc:
        out = p.wait()
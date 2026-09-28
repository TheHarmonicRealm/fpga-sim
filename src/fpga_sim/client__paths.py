from pathlib import Path

top_folder = Path(__file__).resolve().parent.parent.parent  # i.e. fpga-sim/
python_folder = top_folder.joinpath("src").joinpath("fpga_sim")
waveforms_folder = top_folder.joinpath("waveforms")  # fpga-sim/waveforms/
verilog_folder = top_folder.joinpath("verilog")  # fpga-sim/verilog/

live_sim_folder = verilog_folder.joinpath("live_sim")
testbench_folder = verilog_folder.joinpath("testbench")

board_data = top_folder.joinpath("board_data.toml")
user_board_data = top_folder.joinpath("board_data_user.toml")

apple_game_svg = python_folder.joinpath("boards/svg/apple_game.svg")

settings_toml = top_folder.joinpath("settings.toml")
docker_tag_filepath = top_folder.joinpath("docker_tag.txt")
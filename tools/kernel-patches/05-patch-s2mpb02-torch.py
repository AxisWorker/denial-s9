#!/usr/bin/env python3
"""
Upgrade S2MPB02 driver (19-0059, TLMM 23/24) to provide BOTH:
  1. /sys/class/leds/white:torch (15-step rear flashlight LED)
  2. Standard Linux regulators s2mpb02-ldo1..18 (Camera Stage 1 power rails!)
AND enable SDM845 &cci (camera I2C controller) and &camss (CSIPHY/CSID/VFE)
in arch/arm64/boot/dts/qcom/sdm845-samsung-starqltechn.dts!
"""

import sys
from pathlib import Path

DRIVER_C = r'''// SPDX-License-Identifier: GPL-2.0
/*
 * Samsung S2MPB02 Camera Sub-PMIC (Rear Torch LED + 18 Camera LDO Regulators)
 * for Samsung Galaxy S9/S9+ (SDM845)
 */

#include <linux/i2c.h>
#include <linux/leds.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/regmap.h>
#include <linux/regulator/driver.h>
#include <linux/regulator/of_regulator.h>

#define S2MPB02_REG_ID			0x00
#define S2MPB02_REG_B1CTRL1		0x0b
#define S2MPB02_REG_B1CTRL2		0x0c
#define S2MPB02_REG_B2CTRL1		0x0d
#define S2MPB02_REG_B2CTRL2		0x0e
#define S2MPB02_REG_BB1CTRL1		0x0f
#define S2MPB02_REG_BB1CTRL2		0x10
#define S2MPB02_REG_FLED_CTRL1		0x12
#define S2MPB02_REG_FLED_CUR1		0x14
#define S2MPB02_REG_FLED_TIME1		0x15
#define S2MPB02_REG_L1CTRL		0x1e
#define S2MPB02_REG_L18CTRL		0x2f
#define S2MPB02_REG_MAX			0x35

#define S2MPB02_FLED_MODE_MASK		0xc0
#define S2MPB02_FLED_MODE_OFF		0x00
#define S2MPB02_FLED_MODE_TORCH_I2C	0xc0

#define S2MPB02_LV_SEL_MASK		0x07
#define S2MPB02_LV_SEL_3100MV		0x04

#define S2MPB02_TORCH_CUR_MASK		0x0f
#define S2MPB02_TORCH_TIME_MASK		0x0f
#define S2MPB02_TORCH_TIME_MAX		0x0f
#define S2MPB02_TORCH_MAX_BRIGHTNESS	15

#define S2MPB02_BUCK_MIN1_UV		400000
#define S2MPB02_BUCK_STEP1_UV		6250
#define S2MPB02_BB_MIN_UV		2600000
#define S2MPB02_BB_STEP_UV		12500
#define S2MPB02_BUCK_VSEL_MASK		0xff
#define S2MPB02_BUCK_ENABLE_MASK	0xc0

#define S2MPB02_LDO_MIN_UV		600000
#define S2MPB02_LDO_STEP1_UV		12500
#define S2MPB02_LDO_STEP2_UV		25000
#define S2MPB02_LDO_VSEL_MASK		0x7f
#define S2MPB02_LDO_ENABLE_MASK		0x80
#define S2MPB02_NUM_REGS		21

struct s2mpb02_dev {
	struct i2c_client *client;
	struct regmap *regmap;
	struct led_classdev cdev;
	struct mutex lock;
};

static const struct regmap_config s2mpb02_regmap_cfg = {
	.reg_bits = 8,
	.val_bits = 8,
	.max_register = S2MPB02_REG_MAX,
};

static const struct regulator_ops s2mpb02_ldo_ops = {
	.list_voltage		= regulator_list_voltage_linear,
	.map_voltage		= regulator_map_voltage_linear,
	.is_enabled		= regulator_is_enabled_regmap,
	.enable			= regulator_enable_regmap,
	.disable		= regulator_disable_regmap,
	.get_voltage_sel	= regulator_get_voltage_sel_regmap,
	.set_voltage_sel	= regulator_set_voltage_sel_regmap,
};

#define S2MPB02_BUCK_DESC(_name, _id, _min, _step, _vsel, _en) { \
	.name		= _name, \
	.of_match	= of_match_ptr(_name), \
	.regulators_node = of_match_ptr("regulators"), \
	.id		= (_id), \
	.ops		= &s2mpb02_ldo_ops, \
	.type		= REGULATOR_VOLTAGE, \
	.owner		= THIS_MODULE, \
	.min_uV		= (_min), \
	.uV_step	= (_step), \
	.n_voltages	= 256, \
	.vsel_reg	= (_vsel), \
	.vsel_mask	= S2MPB02_BUCK_VSEL_MASK, \
	.enable_reg	= (_en), \
	.enable_mask	= S2MPB02_BUCK_ENABLE_MASK, \
	.enable_val	= S2MPB02_BUCK_ENABLE_MASK, \
	.disable_val	= 0x00, \
}

#define S2MPB02_LDO_DESC(_n, _step) { \
	.name		= "s2mpb02-ldo" #_n, \
	.of_match	= of_match_ptr("s2mpb02-ldo" #_n), \
	.regulators_node = of_match_ptr("regulators"), \
	.id		= 3 + ((_n) - 1), \
	.ops		= &s2mpb02_ldo_ops, \
	.type		= REGULATOR_VOLTAGE, \
	.owner		= THIS_MODULE, \
	.min_uV		= S2MPB02_LDO_MIN_UV, \
	.uV_step	= (_step), \
	.n_voltages	= 128, \
	.vsel_reg	= S2MPB02_REG_L1CTRL + ((_n) - 1), \
	.vsel_mask	= S2MPB02_LDO_VSEL_MASK, \
	.enable_reg	= S2MPB02_REG_L1CTRL + ((_n) - 1), \
	.enable_mask	= S2MPB02_LDO_ENABLE_MASK, \
}

static const struct regulator_desc s2mpb02_reg_descs[S2MPB02_NUM_REGS] = {
	S2MPB02_BUCK_DESC("s2mpb02-buck1", 0, S2MPB02_BUCK_MIN1_UV, S2MPB02_BUCK_STEP1_UV,
			  S2MPB02_REG_B1CTRL2, S2MPB02_REG_B1CTRL1),
	S2MPB02_BUCK_DESC("s2mpb02-buck2", 1, S2MPB02_BUCK_MIN1_UV, S2MPB02_BUCK_STEP1_UV,
			  S2MPB02_REG_B2CTRL2, S2MPB02_REG_B2CTRL1),
	S2MPB02_BUCK_DESC("s2mpb02-bb",    2, S2MPB02_BB_MIN_UV,    S2MPB02_BB_STEP_UV,
			  S2MPB02_REG_BB1CTRL2, S2MPB02_REG_BB1CTRL1),
	S2MPB02_LDO_DESC(1,  S2MPB02_LDO_STEP1_UV),
	S2MPB02_LDO_DESC(2,  S2MPB02_LDO_STEP1_UV),
	S2MPB02_LDO_DESC(3,  S2MPB02_LDO_STEP1_UV),
	S2MPB02_LDO_DESC(4,  S2MPB02_LDO_STEP1_UV),
	S2MPB02_LDO_DESC(5,  S2MPB02_LDO_STEP1_UV),
	S2MPB02_LDO_DESC(6,  S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(7,  S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(8,  S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(9,  S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(10, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(11, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(12, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(13, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(14, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(15, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(16, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(17, S2MPB02_LDO_STEP2_UV),
	S2MPB02_LDO_DESC(18, S2MPB02_LDO_STEP2_UV),
};

static int s2mpb02_torch_set(struct led_classdev *cdev, enum led_brightness brt)
{
	struct s2mpb02_dev *s2 = container_of(cdev, struct s2mpb02_dev, cdev);
	int ret;

	if (brt > S2MPB02_TORCH_MAX_BRIGHTNESS)
		brt = S2MPB02_TORCH_MAX_BRIGHTNESS;

	mutex_lock(&s2->lock);
	if (brt == LED_OFF) {
		ret = regmap_update_bits(s2->regmap, S2MPB02_REG_FLED_CTRL1,
					 S2MPB02_FLED_MODE_MASK,
					 S2MPB02_FLED_MODE_OFF);
	} else {
		ret = regmap_update_bits(s2->regmap, S2MPB02_REG_FLED_TIME1,
					 S2MPB02_TORCH_TIME_MASK,
					 S2MPB02_TORCH_TIME_MAX);
		if (!ret)
			ret = regmap_update_bits(s2->regmap, S2MPB02_REG_FLED_CUR1,
						 S2MPB02_TORCH_CUR_MASK, (u8)brt);
		if (!ret)
			ret = regmap_update_bits(s2->regmap, S2MPB02_REG_FLED_CTRL1,
						 S2MPB02_FLED_MODE_MASK,
						 S2MPB02_FLED_MODE_TORCH_I2C);
	}
	mutex_unlock(&s2->lock);

	return ret;
}

static int s2mpb02_torch_probe(struct i2c_client *client)
{
	struct s2mpb02_dev *s2;
	struct regulator_config rcfg = {};
	unsigned int id = 0;
	int i, ret, reg_cnt = 0;

	s2 = devm_kzalloc(&client->dev, sizeof(*s2), GFP_KERNEL);
	if (!s2)
		return -ENOMEM;

	s2->client = client;
	mutex_init(&s2->lock);
	i2c_set_clientdata(client, s2);

	s2->regmap = devm_regmap_init_i2c(client, &s2mpb02_regmap_cfg);
	if (IS_ERR(s2->regmap))
		return PTR_ERR(s2->regmap);

	ret = regmap_read(s2->regmap, S2MPB02_REG_ID, &id);
	if (ret < 0)
		return dev_err_probe(&client->dev, ret,
				     "failed to read S2MPB02 ID\n");

	/* Ensure torch starts OFF with safe 3.1V LV cutoff */
	regmap_update_bits(s2->regmap, S2MPB02_REG_FLED_CTRL1,
			   S2MPB02_FLED_MODE_MASK | S2MPB02_LV_SEL_MASK,
			   S2MPB02_FLED_MODE_OFF | S2MPB02_LV_SEL_3100MV);

	s2->cdev.name = "white:torch";
	s2->cdev.max_brightness = S2MPB02_TORCH_MAX_BRIGHTNESS;
	s2->cdev.brightness_set_blocking = s2mpb02_torch_set;

	ret = devm_led_classdev_register(&client->dev, &s2->cdev);
	if (ret)
		return dev_err_probe(&client->dev, ret,
				     "failed to register torch LED\n");

	/* Register S2MPB02 upstream BUCK1/BUCK2/BB + 18 camera LDO regulators */
	rcfg.dev = &client->dev;
	rcfg.regmap = s2->regmap;
	for (i = 0; i < S2MPB02_NUM_REGS; i++) {
		struct regulator_dev *rdev = devm_regulator_register(&client->dev,
								     &s2mpb02_reg_descs[i],
								     &rcfg);
		if (!IS_ERR(rdev))
			reg_cnt++;
	}

	dev_info(&client->dev, "S2MPB02 ready (ID=0x%02x, torch + %d regulators)\n",
		 id, reg_cnt);
	return 0;
}

static void s2mpb02_torch_shutdown(struct i2c_client *client)
{
	struct s2mpb02_dev *s2 = i2c_get_clientdata(client);

	if (s2 && s2->regmap)
		regmap_update_bits(s2->regmap, S2MPB02_REG_FLED_CTRL1,
				   S2MPB02_FLED_MODE_MASK, S2MPB02_FLED_MODE_OFF);
}

static void s2mpb02_torch_remove(struct i2c_client *client)
{
	s2mpb02_torch_shutdown(client);
}

static const struct of_device_id s2mpb02_torch_of_match[] = {
	{ .compatible = "samsung,s2mpb02-torch" },
	{ }
};
MODULE_DEVICE_TABLE(of, s2mpb02_torch_of_match);

static const struct i2c_device_id s2mpb02_torch_id[] = {
	{ "s2mpb02-torch" },
	{ }
};
MODULE_DEVICE_TABLE(i2c, s2mpb02_torch_id);

static struct i2c_driver s2mpb02_torch_driver = {
	.driver = {
		.name = "s2mpb02-torch",
		.of_match_table = s2mpb02_torch_of_match,
	},
	.probe = s2mpb02_torch_probe,
	.remove = s2mpb02_torch_remove,
	.shutdown = s2mpb02_torch_shutdown,
	.id_table = s2mpb02_torch_id,
};
module_i2c_driver(s2mpb02_torch_driver);

MODULE_DESCRIPTION("Samsung S2MPB02 Rear Torch LED + Camera LDO Regulator driver");
MODULE_LICENSE("GPL");
'''

KCONFIG_SNIPPET = """
config LEDS_S2MPB02_TORCH
\ttristate "Samsung S2MPB02 Rear Torch LED + Camera LDO support"
\tdepends on LEDS_CLASS && I2C && REGULATOR
\tselect REGMAP_I2C
\thelp
\t  Say Y here to enable the rear torch/flashlight LED and 18 camera
\t  LDO regulators on Samsung S2MPB02 camera sub-PMIC (Galaxy S9/S9+).
"""

MAKEFILE_LINE = "obj-$(CONFIG_LEDS_S2MPB02_TORCH)\t\t+= leds-s2mpb02-torch.o\n"

S2MPB03_DRIVER_C = r'''// SPDX-License-Identifier: GPL-2.0
/*
 * Samsung S2MPB03 7-Channel Camera Sub-PMIC Regulator Driver
 * for Samsung Galaxy S9/S9+ (SM-G9650 / SDM845) Rear Main Camera (IMX345) & Dual OIS
 */

#include <linux/i2c.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/regmap.h>
#include <linux/regulator/driver.h>
#include <linux/regulator/of_regulator.h>

#define S2MPB03_REG_PMIC_ID		0x00
#define S2MPB03_REG_STATUS		0x01
#define S2MPB03_REG_CTRL		0x02
#define S2MPB03_REG_LDO1_CTRL		0x03
#define S2MPB03_REG_LDO2_CTRL		0x04
#define S2MPB03_REG_LDO3_CTRL		0x05
#define S2MPB03_REG_LDO4_CTRL		0x06
#define S2MPB03_REG_LDO5_CTRL		0x07
#define S2MPB03_REG_LDO6_CTRL		0x08
#define S2MPB03_REG_LDO7_CTRL		0x09
#define S2MPB03_REG_LDO_SLEW1		0x0a
#define S2MPB03_REG_LDO_SLEW2		0x0b
#define S2MPB03_REG_MAX			0x0b

#define S2MPB03_LDO_MIN1_UV		700000
#define S2MPB03_LDO_MIN2_UV		1800000
#define S2MPB03_LDO_STEP1_UV		25000
#define S2MPB03_LDO_STEP2_UV		12500
#define S2MPB03_LDO_VSEL_MASK		0x3f
#define S2MPB03_LDO_ENABLE_MASK		0x80
#define S2MPB03_NUM_LDOS		7

static const struct regmap_config s2mpb03_regmap_cfg = {
	.reg_bits = 8,
	.val_bits = 8,
	.max_register = S2MPB03_REG_MAX,
};

static const struct regulator_ops s2mpb03_ldo_ops = {
	.list_voltage		= regulator_list_voltage_linear,
	.map_voltage		= regulator_map_voltage_linear,
	.is_enabled		= regulator_is_enabled_regmap,
	.enable			= regulator_enable_regmap,
	.disable		= regulator_disable_regmap,
	.get_voltage_sel	= regulator_get_voltage_sel_regmap,
	.set_voltage_sel	= regulator_set_voltage_sel_regmap,
};

#define S2MPB03_LDO_DESC(_n, _min, _step) { \
	.name		= "s2mpb03-ldo" #_n, \
	.of_match	= of_match_ptr("s2mpb03-ldo" #_n), \
	.regulators_node = of_match_ptr("regulators"), \
	.id		= (_n) - 1, \
	.ops		= &s2mpb03_ldo_ops, \
	.type		= REGULATOR_VOLTAGE, \
	.owner		= THIS_MODULE, \
	.min_uV		= (_min), \
	.uV_step	= (_step), \
	.n_voltages	= 64, \
	.vsel_reg	= S2MPB03_REG_LDO1_CTRL + ((_n) - 1), \
	.vsel_mask	= S2MPB03_LDO_VSEL_MASK, \
	.enable_reg	= S2MPB03_REG_LDO1_CTRL + ((_n) - 1), \
	.enable_mask	= S2MPB03_LDO_ENABLE_MASK, \
	.enable_time	= 150, \
}

static const struct regulator_desc s2mpb03_ldo_descs[S2MPB03_NUM_LDOS] = {
	S2MPB03_LDO_DESC(1, S2MPB03_LDO_MIN1_UV, S2MPB03_LDO_STEP2_UV),
	S2MPB03_LDO_DESC(2, S2MPB03_LDO_MIN1_UV, S2MPB03_LDO_STEP2_UV),
	S2MPB03_LDO_DESC(3, S2MPB03_LDO_MIN1_UV, S2MPB03_LDO_STEP1_UV),
	S2MPB03_LDO_DESC(4, S2MPB03_LDO_MIN1_UV, S2MPB03_LDO_STEP2_UV),
	S2MPB03_LDO_DESC(5, S2MPB03_LDO_MIN2_UV, S2MPB03_LDO_STEP1_UV),
	S2MPB03_LDO_DESC(6, S2MPB03_LDO_MIN2_UV, S2MPB03_LDO_STEP1_UV),
	S2MPB03_LDO_DESC(7, S2MPB03_LDO_MIN2_UV, S2MPB03_LDO_STEP1_UV),
};

static int s2mpb03_probe(struct i2c_client *client)
{
	struct regulator_config rcfg = {};
	struct regmap *regmap;
	unsigned int id = 0;
	int i, ret, cnt = 0;

	regmap = devm_regmap_init_i2c(client, &s2mpb03_regmap_cfg);
	if (IS_ERR(regmap))
		return PTR_ERR(regmap);

	ret = regmap_read(regmap, S2MPB03_REG_PMIC_ID, &id);
	if (ret < 0)
		return dev_err_probe(&client->dev, ret,
				     "failed to read S2MPB03 PMIC ID\n");

	/*
	 * Samsung factory hardware-protection init (additional_reg_init):
	 *  - Disable LDO2 remote sense (SLEW1 bit 0 = 0)
	 *  - Set LDO5 (3.2V) & LDO6 (2.85V) soft-start to 10mV/us (SLEW2[7:4] = 0)
	 *  - Enable LDO2 (1.1V IMX345 3-stack DRAM) active discharge (SLEW2 bit 1 = 1)
	 */
	regmap_update_bits(regmap, S2MPB03_REG_LDO_SLEW1, 0x01, 0x00);
	regmap_update_bits(regmap, S2MPB03_REG_LDO_SLEW2, 0xf2, 0x02);

	rcfg.dev = &client->dev;
	rcfg.regmap = regmap;
	for (i = 0; i < S2MPB03_NUM_LDOS; i++) {
		struct regulator_dev *rdev = devm_regulator_register(&client->dev,
								     &s2mpb03_ldo_descs[i],
								     &rcfg);
		if (!IS_ERR(rdev))
			cnt++;
	}

	dev_info(&client->dev, "S2MPB03 ready (ID=0x%02x, %d camera LDOs)\n", id, cnt);
	return 0;
}

static const struct of_device_id s2mpb03_of_match[] = {
	{ .compatible = "samsung,s2mpb03pmic" },
	{ }
};
MODULE_DEVICE_TABLE(of, s2mpb03_of_match);

static const struct i2c_device_id s2mpb03_id[] = {
	{ "s2mpb03" },
	{ }
};
MODULE_DEVICE_TABLE(i2c, s2mpb03_id);

static struct i2c_driver s2mpb03_driver = {
	.driver = {
		.name = "s2mpb03-regulator",
		.of_match_table = s2mpb03_of_match,
	},
	.probe = s2mpb03_probe,
	.id_table = s2mpb03_id,
};
module_i2c_driver(s2mpb03_driver);

MODULE_DESCRIPTION("Samsung S2MPB03 7-Channel Camera Sub-PMIC Regulator Driver");
MODULE_LICENSE("GPL");
'''

S2MPB03_KCONFIG_SNIPPET = """
config REGULATOR_S2MPB03
\ttristate "Samsung S2MPB03 7-channel camera sub-PMIC regulator"
\tdepends on I2C
\tselect REGMAP_I2C
\thelp
\t  Say Y here to enable the Samsung S2MPB03 7-channel LDO sub-PMIC
\t  powering the rear main IMX345 camera and dual OIS on Galaxy S9/S9+.
"""

S2MPB03_MAKEFILE_LINE = "obj-$(CONFIG_REGULATOR_S2MPB03) += s2mpb03-regulator.o\n"

DTS_SNIPPET = """
/* SM-G9650 Camera Sub-PMIC (Samsung S2MPB02 @ I2C 0x59, TLMM 23/24) + CCI/CAMSS */
/ {
\ti2c-s2mpb02 {
\t\tcompatible = "i2c-gpio";
\t\tsda-gpios = <&tlmm 23 (GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN)>;
\t\tscl-gpios = <&tlmm 24 (GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN)>;
\t\ti2c-gpio,delay-us = <2>;
\t\t#address-cells = <1>;
\t\t#size-cells = <0>;

\t\ts2mpb02_torch: pmic@59 {
\t\t\tcompatible = "samsung,s2mpb02-torch";
\t\t\treg = <0x59>;

\t\t\tregulators {
\t\t\t\ts2mpb02_b1: s2mpb02-buck1 {
\t\t\t\t\tregulator-name = "s2mpb02-buck1";
\t\t\t\t\tregulator-min-microvolt = <1300000>;
\t\t\t\t\tregulator-max-microvolt = <1300000>;
\t\t\t\t\tregulator-always-on;
\t\t\t\t};
\t\t\t\ts2mpb02_b2: s2mpb02-buck2 {
\t\t\t\t\tregulator-name = "s2mpb02-buck2";
\t\t\t\t\tregulator-min-microvolt = <1300000>;
\t\t\t\t\tregulator-max-microvolt = <1300000>;
\t\t\t\t\tregulator-always-on;
\t\t\t\t};
\t\t\t\ts2mpb02_bb: s2mpb02-bb {
\t\t\t\t\tregulator-name = "s2mpb02-bb";
\t\t\t\t\tregulator-min-microvolt = <3500000>;
\t\t\t\t\tregulator-max-microvolt = <3500000>;
\t\t\t\t\tregulator-always-on;
\t\t\t\t};
\t\t\t\ts2mpb02_l3: s2mpb02-ldo3 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo3";
\t\t\t\t\tregulator-min-microvolt = <1000000>;
\t\t\t\t\tregulator-max-microvolt = <1000000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l5: s2mpb02-ldo5 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo5";
\t\t\t\t\tregulator-min-microvolt = <1050000>;
\t\t\t\t\tregulator-max-microvolt = <1050000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l6: s2mpb02-ldo6 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo6";
\t\t\t\t\tregulator-min-microvolt = <1800000>;
\t\t\t\t\tregulator-max-microvolt = <1800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l7: s2mpb02-ldo7 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo7";
\t\t\t\t\tregulator-min-microvolt = <1800000>;
\t\t\t\t\tregulator-max-microvolt = <1800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l10: s2mpb02-ldo10 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo10";
\t\t\t\t\tregulator-min-microvolt = <1800000>;
\t\t\t\t\tregulator-max-microvolt = <1800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l11: s2mpb02-ldo11 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo11";
\t\t\t\t\tregulator-min-microvolt = <2800000>;
\t\t\t\t\tregulator-max-microvolt = <2800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l12: s2mpb02-ldo12 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo12";
\t\t\t\t\tregulator-min-microvolt = <2800000>;
\t\t\t\t\tregulator-max-microvolt = <2800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l13: s2mpb02-ldo13 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo13";
\t\t\t\t\tregulator-min-microvolt = <2800000>;
\t\t\t\t\tregulator-max-microvolt = <2800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l14: s2mpb02-ldo14 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo14";
\t\t\t\t\tregulator-min-microvolt = <3300000>;
\t\t\t\t\tregulator-max-microvolt = <3300000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l15: s2mpb02-ldo15 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo15";
\t\t\t\t\tregulator-min-microvolt = <2800000>;
\t\t\t\t\tregulator-max-microvolt = <2800000>;
\t\t\t\t};
\t\t\t\ts2mpb02_l16: s2mpb02-ldo16 {
\t\t\t\t\tregulator-name = "s2mpb02-ldo16";
\t\t\t\t\tregulator-min-microvolt = <2800000>;
\t\t\t\t\tregulator-max-microvolt = <2800000>;
\t\t\t\t};
\t\t\t};
\t\t};
\t};

\t/* SM-G9650 Rear Main Camera Sub-PMIC (Samsung S2MPB03 @ I2C 0x56, TLMM 11/74) */
\ti2c-s2mpb03 {
\t\tcompatible = "i2c-gpio";
\t\tsda-gpios = <&tlmm 11 (GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN)>;
\t\tscl-gpios = <&tlmm 74 (GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN)>;
\t\ti2c-gpio,delay-us = <2>;
\t\t#address-cells = <1>;
\t\t#size-cells = <0>;

\t\ts2mpb03_pmic: pmic@56 {
\t\t\tcompatible = "samsung,s2mpb03pmic";
\t\t\treg = <0x56>;

\t\t\tregulators {
\t\t\t\ts2mpb03_l1: s2mpb03-ldo1 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo1";
\t\t\t\t\tregulator-min-microvolt = <1000000>;
\t\t\t\t\tregulator-max-microvolt = <1050000>;
\t\t\t\t};
\t\t\t\ts2mpb03_l2: s2mpb03-ldo2 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo2";
\t\t\t\t\tregulator-min-microvolt = <1100000>;
\t\t\t\t\tregulator-max-microvolt = <1100000>;
\t\t\t\t};
\t\t\t\ts2mpb03_l3: s2mpb03-ldo3 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo3";
\t\t\t\t\tregulator-min-microvolt = <1800000>;
\t\t\t\t\tregulator-max-microvolt = <1800000>;
\t\t\t\t};
\t\t\t\ts2mpb03_l4: s2mpb03-ldo4 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo4";
\t\t\t\t\tregulator-min-microvolt = <1100000>;
\t\t\t\t\tregulator-max-microvolt = <1100000>;
\t\t\t\t};
\t\t\t\ts2mpb03_l5: s2mpb03-ldo5 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo5";
\t\t\t\t\tregulator-min-microvolt = <3200000>;
\t\t\t\t\tregulator-max-microvolt = <3200000>;
\t\t\t\t};
\t\t\t\ts2mpb03_l6: s2mpb03-ldo6 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo6";
\t\t\t\t\tregulator-min-microvolt = <2850000>;
\t\t\t\t\tregulator-max-microvolt = <2850000>;
\t\t\t\t};
\t\t\t\ts2mpb03_l7: s2mpb03-ldo7 {
\t\t\t\t\tregulator-name = "s2mpb03-ldo7";
\t\t\t\t\tregulator-min-microvolt = <2800000>;
\t\t\t\t\tregulator-max-microvolt = <2800000>;
\t\t\t\t};
\t\t\t};
\t\t};
\t};
};

&cci {
\t/* Shared MCLK0 (TLMM 13) owned here so IMX345 + S5K3M3 never conflict on pinmux */
\tpinctrl-0 = <&cci0_default &cci1_default &cam_mclk0_default>;
\tpinctrl-1 = <&cci0_sleep &cci1_sleep &cam_mclk0_sleep>;
\tstatus = "okay";
};

&camss {
\tvdda-phy-supply = <&vreg_l1a_0p875>;
\tvdda-pll-supply = <&vreg_l26a_1p2>;
\tvdda-csi0-supply = <&vdda_mipi_csi0_0p9>;
\tvdda-csi1-supply = <&vdda_mipi_csi1_0p9>;
\tvdda-csi2-supply = <&vdda_mipi_csi2_0p9>;
\tstatus = "okay";
};
"""


def main():
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <kernel-src-dir>", file=sys.stderr)
        sys.exit(1)
    src = Path(sys.argv[1])

    drv = src / "drivers/leds/leds-s2mpb02-torch.c"
    drv.write_text(DRIVER_C, encoding="utf-8")
    print(f"Wrote {drv}")

    kcfg = src / "drivers/leds/Kconfig"
    kt = kcfg.read_text(encoding="utf-8")
    if "LEDS_S2MPB02_TORCH" not in kt:
        idx = kt.rfind("endif # NEW_LEDS")
        if idx == -1:
            kt += KCONFIG_SNIPPET
        else:
            kt = kt[:idx] + KCONFIG_SNIPPET + "\n" + kt[idx:]
        kcfg.write_text(kt, encoding="utf-8")
        print(f"Patched {kcfg}")

    mk = src / "drivers/leds/Makefile"
    mt = mk.read_text(encoding="utf-8")
    if "LEDS_S2MPB02_TORCH" not in mt:
        mt += MAKEFILE_LINE
        mk.write_text(mt, encoding="utf-8")
        print(f"Patched {mk}")

    # Install Samsung S2MPB03 7-LDO rear-main camera PMIC driver
    s3_drv = src / "drivers/regulator/s2mpb03-regulator.c"
    s3_drv.write_text(S2MPB03_DRIVER_C, encoding="utf-8")
    print(f"Wrote {s3_drv}")

    rk = src / "drivers/regulator/Kconfig"
    rkt = rk.read_text(encoding="utf-8")
    if "REGULATOR_S2MPB03" not in rkt:
        idx = rkt.rfind("endif")
        rkt = rkt[:idx] + S2MPB03_KCONFIG_SNIPPET + "\n" + rkt[idx:]
        rk.write_text(rkt, encoding="utf-8")
        print(f"Patched {rk}")

    rmk = src / "drivers/regulator/Makefile"
    rmkt = rmk.read_text(encoding="utf-8")
    if "REGULATOR_S2MPB03" not in rmkt:
        rmkt += S2MPB03_MAKEFILE_LINE
        rmk.write_text(rmkt, encoding="utf-8")
        print(f"Patched {rmk}")

    dts = src / "arch/arm64/boot/dts/qcom/sdm845-samsung-starqltechn.dts"
    dt = dts.read_text(encoding="utf-8")
    if "samsung,s2mpb02-torch" not in dt:
        dt += DTS_SNIPPET
        dts.write_text(dt, encoding="utf-8")
        print(f"Patched {dts}")


if __name__ == "__main__":
    main()

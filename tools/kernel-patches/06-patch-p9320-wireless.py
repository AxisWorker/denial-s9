#!/usr/bin/env python3
"""
Add a clean mainline-compatible IDT P9320 Qi Wireless Charging Receiver driver
(drivers/power/supply/idt-p9320-wireless.c) for Samsung Galaxy S9+ (SM-G9650):
  - I2C-GPIO bus on TLMM 91 (SDA) / TLMM 92 (SCL), address 0x3b
  - WPC_DET GPIO on pm8998_gpios 17 (active-low when on Qi pad)
  - Exposes /sys/class/power_supply/wireless (online, status, voltage_now,
    current_now, temp, health) with 16-bit big-endian IDT register reads
  - Safe when off Qi pad (P9320 is pad-powered; never fails probe or spams I2C)
"""

import sys
from pathlib import Path

DRIVER_C = r'''// SPDX-License-Identifier: GPL-2.0
/*
 * IDT P9320 Qi Wireless Power Receiver driver for Samsung Galaxy S9/S9+
 */

#include <linux/gpio/consumer.h>
#include <linux/i2c.h>
#include <linux/interrupt.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/power_supply.h>

#define P9320_REG_CHIP_ID		0x0000
#define P9320_REG_FW_MAJOR		0x0004
#define P9320_REG_SYS_OP_MODE		0x002b
#define P9320_REG_ADC_VOUT		0x003c
#define P9320_REG_ADC_VRECT		0x0040
#define P9320_REG_ADC_RX_IOUT		0x0044
#define P9320_REG_ADC_DIE_TEMP		0x0046

struct p9320_data {
	struct i2c_client *client;
	struct power_supply *psy;
	struct gpio_desc *wpc_det;
	struct mutex lock;
};

static int p9320_read_regs(struct i2c_client *client, u16 reg, u8 *buf, int len)
{
	u8 addr[2] = { reg >> 8, reg & 0xff };
	struct i2c_msg msgs[2] = {
		{
			.addr = client->addr,
			.flags = 0,
			.len = 2,
			.buf = addr,
		},
		{
			.addr = client->addr,
			.flags = I2C_M_RD,
			.len = len,
			.buf = buf,
		},
	};
	int ret;

	ret = i2c_transfer(client->adapter, msgs, 2);
	if (ret < 0)
		return ret;

	return ret == 2 ? 0 : -EIO;
}

static int p9320_read_u16(struct i2c_client *client, u16 reg, u16 *val)
{
	u8 buf[2];
	int ret;

	ret = p9320_read_regs(client, reg, buf, 2);
	if (ret)
		return ret;

	*val = (u16)buf[0] | ((u16)buf[1] << 8);
	return 0;
}

static bool p9320_is_online(struct p9320_data *data)
{
	u16 id;

	if (data->wpc_det) {
		int det = gpiod_get_value_cansleep(data->wpc_det);
		if (det >= 0)
			return det > 0;
	}

	return p9320_read_u16(data->client, P9320_REG_CHIP_ID, &id) == 0 && id != 0;
}

static enum power_supply_property p9320_props[] = {
	POWER_SUPPLY_PROP_ONLINE,
	POWER_SUPPLY_PROP_STATUS,
	POWER_SUPPLY_PROP_HEALTH,
	POWER_SUPPLY_PROP_VOLTAGE_NOW,
	POWER_SUPPLY_PROP_CURRENT_NOW,
	POWER_SUPPLY_PROP_TEMP,
};

static int p9320_get_property(struct power_supply *psy,
			      enum power_supply_property psp,
			      union power_supply_propval *val)
{
	struct p9320_data *data = power_supply_get_drvdata(psy);
	bool online;
	u16 raw = 0;
	int ret;

	mutex_lock(&data->lock);
	online = p9320_is_online(data);

	switch (psp) {
	case POWER_SUPPLY_PROP_ONLINE:
		val->intval = online ? 1 : 0;
		break;

	case POWER_SUPPLY_PROP_STATUS:
		val->intval = online ? POWER_SUPPLY_STATUS_CHARGING
				     : POWER_SUPPLY_STATUS_NOT_CHARGING;
		break;

	case POWER_SUPPLY_PROP_HEALTH:
		val->intval = POWER_SUPPLY_HEALTH_GOOD;
		break;

	case POWER_SUPPLY_PROP_VOLTAGE_NOW:
		if (!online) {
			val->intval = 0;
		} else {
			ret = p9320_read_u16(data->client, P9320_REG_ADC_VOUT, &raw);
			/* 12-bit ADC in mV -> uV */
			val->intval = ret ? 0 : ((int)(raw & 0x0fff) * 1000);
		}
		break;

	case POWER_SUPPLY_PROP_CURRENT_NOW:
		if (!online) {
			val->intval = 0;
		} else {
			ret = p9320_read_u16(data->client, P9320_REG_ADC_RX_IOUT, &raw);
			/* 12-bit ADC in mA -> uA */
			val->intval = ret ? 0 : ((int)(raw & 0x0fff) * 1000);
		}
		break;

	case POWER_SUPPLY_PROP_TEMP:
		if (!online) {
			val->intval = 250;
		} else {
			ret = p9320_read_u16(data->client, P9320_REG_ADC_DIE_TEMP, &raw);
			val->intval = ret ? 250 : ((int)(raw & 0x0fff) * 10);
		}
		break;

	default:
		mutex_unlock(&data->lock);
		return -EINVAL;
	}

	mutex_unlock(&data->lock);
	return 0;
}

static irqreturn_t p9320_det_irq(int irq, void *dev_id)
{
	struct p9320_data *data = dev_id;

	if (data->psy)
		power_supply_changed(data->psy);

	return IRQ_HANDLED;
}

static ssize_t chip_id_show(struct device *dev,
			    struct device_attribute *attr, char *buf)
{
	struct p9320_data *data = dev_get_drvdata(dev);
	u16 id = 0;

	if (!p9320_is_online(data) ||
	    p9320_read_u16(data->client, P9320_REG_CHIP_ID, &id))
		return sysfs_emit(buf, "offline\n");

	return sysfs_emit(buf, "0x%04x\n", id);
}
static DEVICE_ATTR_RO(chip_id);

static ssize_t vrect_mv_show(struct device *dev,
			     struct device_attribute *attr, char *buf)
{
	struct p9320_data *data = dev_get_drvdata(dev);
	u16 raw = 0;

	if (!p9320_is_online(data) ||
	    p9320_read_u16(data->client, P9320_REG_ADC_VRECT, &raw))
		return sysfs_emit(buf, "0\n");

	return sysfs_emit(buf, "%u\n", raw & 0x0fff);
}
static DEVICE_ATTR_RO(vrect_mv);

static struct attribute *p9320_attrs[] = {
	&dev_attr_chip_id.attr,
	&dev_attr_vrect_mv.attr,
	NULL,
};
ATTRIBUTE_GROUPS(p9320);

static const struct power_supply_desc p9320_psy_desc = {
	.name = "wireless",
	.type = POWER_SUPPLY_TYPE_WIRELESS,
	.properties = p9320_props,
	.num_properties = ARRAY_SIZE(p9320_props),
	.get_property = p9320_get_property,
};

static int p9320_probe(struct i2c_client *client)
{
	struct p9320_data *data;
	struct power_supply_config cfg = {};
	int det_irq, ret;

	data = devm_kzalloc(&client->dev, sizeof(*data), GFP_KERNEL);
	if (!data)
		return -ENOMEM;

	data->client = client;
	mutex_init(&data->lock);
	i2c_set_clientdata(client, data);

	data->wpc_det = devm_gpiod_get_optional(&client->dev, "wpc-det", GPIOD_IN);
	if (IS_ERR(data->wpc_det)) {
		dev_warn(&client->dev, "wpc-det gpio unavailable (%ld), using I2C poll\n",
			 PTR_ERR(data->wpc_det));
		data->wpc_det = NULL;
	}

	cfg.drv_data = data;
	cfg.fwnode = dev_fwnode(&client->dev);
	data->psy = devm_power_supply_register(&client->dev, &p9320_psy_desc, &cfg);
	if (IS_ERR(data->psy))
		return dev_err_probe(&client->dev, PTR_ERR(data->psy),
				     "failed to register wireless power_supply\n");

	if (data->wpc_det) {
		det_irq = gpiod_to_irq(data->wpc_det);
		if (det_irq > 0) {
			ret = devm_request_threaded_irq(&client->dev, det_irq,
							NULL, p9320_det_irq,
							IRQF_TRIGGER_RISING |
							IRQF_TRIGGER_FALLING |
							IRQF_ONESHOT,
							"p9320-wpc-det", data);
			if (ret)
				dev_warn(&client->dev, "wpc-det IRQ request failed: %d\n", ret);
		}
	}

	dev_info(&client->dev, "IDT P9320 wireless charger registered (online=%d)\n",
		 p9320_is_online(data) ? 1 : 0);
	return 0;
}

static const struct of_device_id p9320_of_match[] = {
	{ .compatible = "idt,p9320-wireless" },
	{ }
};
MODULE_DEVICE_TABLE(of, p9320_of_match);

static const struct i2c_device_id p9320_id[] = {
	{ "p9320-wireless" },
	{ }
};
MODULE_DEVICE_TABLE(i2c, p9320_id);

static struct i2c_driver p9320_driver = {
	.driver = {
		.name = "p9320-wireless",
		.of_match_table = p9320_of_match,
		.dev_groups = p9320_groups,
	},
	.probe = p9320_probe,
	.id_table = p9320_id,
};
module_i2c_driver(p9320_driver);

MODULE_DESCRIPTION("IDT P9320 Qi Wireless Charging Receiver driver");
MODULE_LICENSE("GPL");
'''

KCONFIG_SNIPPET = """
config CHARGER_IDT_P9320
\ttristate "IDT P9320 Qi Wireless Charging Receiver"
\tdepends on I2C
\thelp
\t  Say Y here to enable support for the IDT P9320 wireless charging
\t  receiver IC used in Samsung Galaxy S9/S9+.
"""

MAKEFILE_LINE = "obj-$(CONFIG_CHARGER_IDT_P9320)\t\t+= idt-p9320-wireless.o\n"

DTS_SNIPPET = """
/* SM-G9650 Wireless Charging Receiver (IDT P9320 @ I2C 0x3b, TLMM 91/92) */
/ {
\ti2c-p9320 {
\t\tcompatible = "i2c-gpio";
\t\tsda-gpios = <&tlmm 91 (GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN)>;
\t\tscl-gpios = <&tlmm 92 (GPIO_ACTIVE_HIGH | GPIO_OPEN_DRAIN)>;
\t\ti2c-gpio,delay-us = <2>;
\t\t#address-cells = <1>;
\t\t#size-cells = <0>;

\t\twireless_charger: charger@3b {
\t\t\tcompatible = "idt,p9320-wireless";
\t\t\treg = <0x3b>;
\t\t\twpc-det-gpios = <&pm8998_gpios 17 GPIO_ACTIVE_HIGH>;
\t\t};
\t};
};
"""

def main():
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <kernel-src-dir>", file=sys.stderr)
        sys.exit(1)
    src = Path(sys.argv[1])

    drv = src / "drivers/power/supply/idt-p9320-wireless.c"
    drv.write_text(DRIVER_C, encoding="utf-8")
    print(f"Wrote {drv}")

    kcfg = src / "drivers/power/supply/Kconfig"
    kt = kcfg.read_text(encoding="utf-8")
    if "CHARGER_IDT_P9320" not in kt:
        idx = kt.rfind("endif # POWER_SUPPLY")
        if idx == -1:
            kt += KCONFIG_SNIPPET
        else:
            kt = kt[:idx] + KCONFIG_SNIPPET + "\n" + kt[idx:]
        kcfg.write_text(kt, encoding="utf-8")
        print(f"Patched {kcfg}")

    mk = src / "drivers/power/supply/Makefile"
    mt = mk.read_text(encoding="utf-8")
    if "CHARGER_IDT_P9320" not in mt:
        mt += MAKEFILE_LINE
        mk.write_text(mt, encoding="utf-8")
        print(f"Patched {mk}")

    dts = src / "arch/arm64/boot/dts/qcom/sdm845-samsung-starqltechn.dts"
    dt = dts.read_text(encoding="utf-8")
    if "idt,p9320-wireless" not in dt:
        dt += DTS_SNIPPET
        dts.write_text(dt, encoding="utf-8")
        print(f"Patched {dts}")

if __name__ == "__main__":
    main()

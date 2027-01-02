#!/usr/bin/env python3
"""
Upgrade mainline drivers/input/touchscreen/s6sy761.c to a clean stateful driver
for Samsung Galaxy S9+ (SM-G9650, S6SY761 / 0x3761):
  - Shadow state + mutex for touch_functions, glove_mode, wake_gesture, in_lpm
  - Default touch_functions: TOUCH | PALM | WET (matching stock Samsung S9)
  - glove_mode sysfs (0/1, BIT(3) on reg 0x30) for Ultra-Sensitive Touch
  - wake_gesture sysfs bitmask (1=double-tap, 2=single-tap, 4=force-home, default 5)
  - lpm_mode sysfs (0/1) for manual/DPMS LPM control and testing
  - LPM + SPONGE gesture engine (0x91/0x93/0x39/0xE4=1/0x62 + enable_irq_wake)
  - Gesture event decoding (eid=2: double-tap/single-tap -> KEY_WAKEUP, force -> KEY_HOMEPAGE)
"""

import sys
from pathlib import Path

NEW_S6SY761_C = r'''// SPDX-License-Identifier: GPL-2.0
// Samsung S6SY761 Touchscreen device driver
//
// Copyright (c) 2017 Samsung Electronics Co., Ltd.
// Copyright (c) 2017 Andi Shyti <andi@etezian.org>
// Stateful wake-gesture (LPM/SPONGE) and glove-mode extensions for Galaxy S9/S9+.

#include <linux/unaligned.h>
#include <linux/delay.h>
#include <linux/i2c.h>
#include <linux/input/mt.h>
#include <linux/input/touchscreen.h>
#include <linux/interrupt.h>
#include <linux/irq.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/pm_runtime.h>
#include <linux/pm_wakeup.h>
#include <linux/regulator/consumer.h>

/* commands */
#define S6SY761_SENSE_ON		0x10
#define S6SY761_SENSE_OFF		0x11
#define S6SY761_TOUCH_FUNCTION		0x30 /* R/W for get/set (2 bytes) */
#define S6SY761_WAKEUP_GESTURE_MODE	0x39
#define S6SY761_FIRMWARE_INTEGRITY	0x21
#define S6SY761_PANEL_INFO		0x23
#define S6SY761_DEVICE_ID		0x52
#define S6SY761_BOOT_STATUS		0x55
#define S6SY761_READ_ONE_EVENT		0x60
#define S6SY761_READ_ALL_EVENT		0x61
#define S6SY761_CLEAR_EVENT_STACK	0x62
#define S6SY761_SPONGE_WRITE_PARAM	0x91
#define S6SY761_SPONGE_NOTIFY_PACKET	0x93
#define S6SY761_APPLICATION_MODE	0xe4

/* events */
#define S6SY761_EVENT_INFO		0x02
#define S6SY761_EVENT_VENDOR_INFO	0x07

/* info */
#define S6SY761_INFO_BOOT_COMPLETE	0x00

/* firmware status */
#define S6SY761_FW_OK			0x80

/* touchscreen functionalities (reg 0x30) */
#define S6SY761_MASK_TOUCH		BIT(0)
#define S6SY761_MASK_HOVER		BIT(1)
#define S6SY761_MASK_COVER		BIT(2)
#define S6SY761_MASK_GLOVE		BIT(3)
#define S6SY761_MASK_STYLUS		BIT(4)
#define S6SY761_MASK_PALM		BIT(5)
#define S6SY761_MASK_WET		BIT(6)
#define S6SY761_MASK_PROXIMITY		BIT(7)

#define S6SY761_DEFAULT_TOUCH_FUNC	(S6SY761_MASK_TOUCH | \
					 S6SY761_MASK_PALM | \
					 S6SY761_MASK_WET)

/* boot status (BS) */
#define S6SY761_BS_BOOT_LOADER		0x10
#define S6SY761_BS_APPLICATION		0x20

/* event id (byte 0 bits 1:0) */
#define S6SY761_EVENT_ID_COORDINATE	0x00
#define S6SY761_EVENT_ID_STATUS		0x01
#define S6SY761_EVENT_ID_GESTURE	0x02

/* gesture stype (byte 0 bits 5:2) */
#define S6SY761_GESTURE_CODE_SPAY	0x00
#define S6SY761_GESTURE_CODE_DOUBLE_TAP	0x01
#define S6SY761_GESTURE_CODE_FORCE	0x02
#define S6SY761_GESTURE_CODE_SINGLE_TAP	0x04

#define S6SY761_FORCE_PRESSED		0x00
#define S6SY761_FORCE_RELEASED		0x01

/* SPONGE low-power gesture flags */
#define S6SY761_SPONGE_SPAY		BIT(1)
#define S6SY761_SPONGE_AOD		BIT(2)
#define S6SY761_SPONGE_SINGLE_TAP	BIT(3)
#define S6SY761_SPONGE_FORCE_KEY	BIT(6)
#define S6SY761_SPONGE_LPM_FLAG		(S6SY761_SPONGE_SPAY | \
					 S6SY761_SPONGE_AOD | \
					 S6SY761_SPONGE_SINGLE_TAP | \
					 S6SY761_SPONGE_FORCE_KEY)

/* User-facing wake_gesture sysfs bitmask */
#define S6SY761_WAKE_DOUBLE_TAP		BIT(0) /* 1 */
#define S6SY761_WAKE_SINGLE_TAP		BIT(1) /* 2 */
#define S6SY761_WAKE_FORCE_KEY		BIT(2) /* 4 */
#define S6SY761_WAKE_MASK		(S6SY761_WAKE_DOUBLE_TAP | \
					 S6SY761_WAKE_SINGLE_TAP | \
					 S6SY761_WAKE_FORCE_KEY)
#define S6SY761_WAKE_DEFAULT		(S6SY761_WAKE_DOUBLE_TAP | \
					 S6SY761_WAKE_FORCE_KEY)

/* event register masks */
#define S6SY761_MASK_TOUCH_STATE	0xc0 /* byte 0 */
#define S6SY761_MASK_TID		0x3c
#define S6SY761_MASK_EID		0x03
#define S6SY761_MASK_X			0xf0 /* byte 3 */
#define S6SY761_MASK_Y			0x0f
#define S6SY761_MASK_Z			0x3f /* byte 6 */
#define S6SY761_MASK_LEFT_EVENTS	0x3f /* byte 7 */
#define S6SY761_MASK_TOUCH_TYPE		0xc0 /* MSB in byte 6, LSB in byte 7 */

/* event touch state values */
#define S6SY761_TS_NONE			0x00
#define S6SY761_TS_PRESS		0x01
#define S6SY761_TS_MOVE			0x02
#define S6SY761_TS_RELEASE		0x03

/* application modes */
#define S6SY761_APP_NORMAL		0x0
#define S6SY761_APP_LOW_POWER		0x1
#define S6SY761_APP_TEST		0x2
#define S6SY761_APP_FLASH		0x3
#define S6SY761_APP_SLEEP		0x4

#define S6SY761_EVENT_SIZE		8
#define S6SY761_EVENT_COUNT		32
#define S6SY761_DEVID_SIZE		3
#define S6SY761_PANEL_ID_SIZE		11
#define S6SY761_TS_STATUS_SIZE		5
#define S6SY761_MAX_FINGERS		10

#define S6SY761_DEV_NAME	"s6sy761"

enum s6sy761_regulators {
	S6SY761_REGULATOR_VDD,
	S6SY761_REGULATOR_AVDD,
};

struct s6sy761_data {
	struct i2c_client *client;
	struct regulator_bulk_data regulators[2];
	struct input_dev *input;
	struct touchscreen_properties prop;
	struct mutex lock;

	u8 data[S6SY761_EVENT_SIZE * S6SY761_EVENT_COUNT];

	u16 devid;
	u8 tx_channel;

	/* Stateful shadow configuration */
	u16 touch_functions;
	u8 wake_gesture;
	bool glove_mode;
	bool in_lpm;
	bool powered;
	bool irq_wake_enabled;
};

static u8 s6sy761_build_lpm_flags(u8 wake_gesture)
{
	u8 flags = 0;

	if (wake_gesture & S6SY761_WAKE_DOUBLE_TAP)
		flags |= S6SY761_SPONGE_AOD;
	if (wake_gesture & S6SY761_WAKE_SINGLE_TAP)
		flags |= S6SY761_SPONGE_SINGLE_TAP;
	if (wake_gesture & S6SY761_WAKE_FORCE_KEY)
		flags |= S6SY761_SPONGE_FORCE_KEY;

	return flags;
}

static int s6sy761_apply_touch_function(struct s6sy761_data *sdata)
{
	u16 func = S6SY761_DEFAULT_TOUCH_FUNC;
	int ret;

	if (sdata->glove_mode)
		func |= S6SY761_MASK_GLOVE;

	sdata->touch_functions = func;

	ret = i2c_smbus_write_word_data(sdata->client,
					S6SY761_TOUCH_FUNCTION, func);
	if (ret < 0)
		dev_err(&sdata->client->dev,
			"failed to write touch_function 0x%04x: %d\n",
			func, ret);

	return ret;
}

static void s6sy761_release_all_fingers(struct s6sy761_data *sdata)
{
	int i;

	if (!sdata->input)
		return;

	for (i = 0; i < sdata->tx_channel; i++) {
		input_mt_slot(sdata->input, i);
		input_mt_report_slot_state(sdata->input, MT_TOOL_FINGER, false);
	}
	input_sync(sdata->input);
}

static int s6sy761_enter_lpm_locked(struct s6sy761_data *sdata)
{
	u8 lpm_flags = s6sy761_build_lpm_flags(sdata->wake_gesture);
	u8 sponge_buf[3] = { 0x00, 0x00, lpm_flags };
	u8 wakeup_cmd = (lpm_flags & S6SY761_SPONGE_LPM_FLAG) >> 1;
	int ret, retry, mode;

	if (!sdata->powered || sdata->in_lpm || !lpm_flags)
		return 0;

	/* Configure SPONGE gesture flags */
	ret = i2c_smbus_write_i2c_block_data(sdata->client,
					     S6SY761_SPONGE_WRITE_PARAM,
					     sizeof(sponge_buf), sponge_buf);
	if (ret < 0)
		dev_warn(&sdata->client->dev,
			 "SPONGE write param failed (%d), continuing\n", ret);
	else
		i2c_smbus_write_byte(sdata->client, S6SY761_SPONGE_NOTIFY_PACKET);

	ret = i2c_smbus_write_byte_data(sdata->client,
					S6SY761_WAKEUP_GESTURE_MODE,
					wakeup_cmd);
	if (ret < 0) {
		dev_err(&sdata->client->dev,
			"failed to set wakeup gesture mode 0x%02x: %d\n",
			wakeup_cmd, ret);
		return ret;
	}

	for (retry = 0; retry < 3; retry++) {
		ret = i2c_smbus_write_byte_data(sdata->client,
						S6SY761_APPLICATION_MODE,
						S6SY761_APP_LOW_POWER);
		if (ret < 0)
			return ret;

		msleep(50);

		mode = i2c_smbus_read_byte_data(sdata->client,
						S6SY761_APPLICATION_MODE);
		if (mode == S6SY761_APP_LOW_POWER)
			break;
	}

	i2c_smbus_write_byte(sdata->client, S6SY761_CLEAR_EVENT_STACK);
	s6sy761_release_all_fingers(sdata);
	sdata->in_lpm = true;

	dev_info(&sdata->client->dev,
		 "entered LPM wake mode (wake_gesture=0x%x, sponge=0x%02x)\n",
		 sdata->wake_gesture, lpm_flags);

	return 0;
}

static int s6sy761_exit_lpm_locked(struct s6sy761_data *sdata)
{
	int ret, retry, mode;

	if (!sdata->powered || !sdata->in_lpm)
		return 0;

	for (retry = 0; retry < 5; retry++) {
		ret = i2c_smbus_write_byte_data(sdata->client,
						S6SY761_APPLICATION_MODE,
						S6SY761_APP_NORMAL);
		if (ret < 0) {
			/* First I2C write in LPM wakes the IC clock and may NACK */
			msleep(15);
			continue;
		}

		msleep(50);

		mode = i2c_smbus_read_byte_data(sdata->client,
						S6SY761_APPLICATION_MODE);
		if (mode == S6SY761_APP_NORMAL)
			break;
	}
	if (ret < 0)
		return ret;

	sdata->in_lpm = false;
	s6sy761_apply_touch_function(sdata);
	i2c_smbus_write_byte(sdata->client, S6SY761_SENSE_ON);

	dev_info(&sdata->client->dev, "exited LPM to normal mode\n");

	return 0;
}

/*
 * We can't simply use i2c_smbus_read_i2c_block_data because we
 * need to read more than 255 bytes
 */
static int s6sy761_read_events(struct s6sy761_data *sdata, u16 n_events)
{
	u8 cmd = S6SY761_READ_ALL_EVENT;
	struct i2c_msg msgs[2] = {
		{
			.addr	= sdata->client->addr,
			.len	= 1,
			.buf	= &cmd,
		},
		{
			.addr	= sdata->client->addr,
			.flags	= I2C_M_RD,
			.len	= (n_events * S6SY761_EVENT_SIZE),
			.buf	= sdata->data + S6SY761_EVENT_SIZE,
		},
	};
	int ret;

	ret = i2c_transfer(sdata->client->adapter, msgs, ARRAY_SIZE(msgs));
	if (ret < 0)
		return ret;

	return ret == ARRAY_SIZE(msgs) ? 0 : -EIO;
}

static void s6sy761_report_coordinates(struct s6sy761_data *sdata,
				       u8 *event, u8 tid)
{
	u8 major = event[4];
	u8 minor = event[5];
	u8 z = event[6] & S6SY761_MASK_Z;
	u16 x = (event[1] << 4) | ((event[3] & S6SY761_MASK_X) >> 4);
	u16 y = (event[2] << 4) | (event[3] & S6SY761_MASK_Y);

	input_mt_slot(sdata->input, tid);

	input_mt_report_slot_state(sdata->input, MT_TOOL_FINGER, true);
	input_report_abs(sdata->input, ABS_MT_POSITION_X, x);
	input_report_abs(sdata->input, ABS_MT_POSITION_Y, y);
	input_report_abs(sdata->input, ABS_MT_TOUCH_MAJOR, major);
	input_report_abs(sdata->input, ABS_MT_TOUCH_MINOR, minor);
	input_report_abs(sdata->input, ABS_MT_PRESSURE, z);

	input_sync(sdata->input);
}

static void s6sy761_report_release(struct s6sy761_data *sdata,
				   u8 *event, u8 tid)
{
	input_mt_slot(sdata->input, tid);
	input_mt_report_slot_state(sdata->input, MT_TOOL_FINGER, false);

	input_sync(sdata->input);
}

static void s6sy761_handle_coordinates(struct s6sy761_data *sdata, u8 *event)
{
	u8 tid;
	u8 touch_state;

	if (unlikely(!(event[0] & S6SY761_MASK_TID)))
		return;

	tid = ((event[0] & S6SY761_MASK_TID) >> 2) - 1;
	touch_state = (event[0] & S6SY761_MASK_TOUCH_STATE) >> 6;

	switch (touch_state) {
	case S6SY761_TS_NONE:
		break;
	case S6SY761_TS_RELEASE:
		s6sy761_report_release(sdata, event, tid);
		break;
	case S6SY761_TS_PRESS:
	case S6SY761_TS_MOVE:
		s6sy761_report_coordinates(sdata, event, tid);
		break;
	}
}

static void s6sy761_handle_gesture(struct s6sy761_data *sdata, u8 *event)
{
	u8 stype = (event[0] >> 2) & 0x0f;
	u8 gid = event[1];

	switch (stype) {
	case S6SY761_GESTURE_CODE_DOUBLE_TAP:
		if (!(sdata->wake_gesture & S6SY761_WAKE_DOUBLE_TAP))
			break;
		dev_info(&sdata->client->dev, "gesture: double-tap wake\n");
		pm_wakeup_event(&sdata->client->dev, 2000);
		input_report_key(sdata->input, KEY_WAKEUP, 1);
		input_sync(sdata->input);
		input_report_key(sdata->input, KEY_WAKEUP, 0);
		input_sync(sdata->input);
		break;

	case S6SY761_GESTURE_CODE_SINGLE_TAP:
		if (!(sdata->wake_gesture & S6SY761_WAKE_SINGLE_TAP))
			break;
		dev_info(&sdata->client->dev, "gesture: single-tap wake\n");
		pm_wakeup_event(&sdata->client->dev, 2000);
		input_report_key(sdata->input, KEY_WAKEUP, 1);
		input_sync(sdata->input);
		input_report_key(sdata->input, KEY_WAKEUP, 0);
		input_sync(sdata->input);
		break;

	case S6SY761_GESTURE_CODE_FORCE:
		if (!(sdata->wake_gesture & S6SY761_WAKE_FORCE_KEY))
			break;
		if (gid == S6SY761_FORCE_PRESSED) {
			dev_info(&sdata->client->dev, "gesture: force home press\n");
			pm_wakeup_event(&sdata->client->dev, 2000);
			input_report_key(sdata->input, KEY_HOMEPAGE, 1);
			input_sync(sdata->input);
		} else {
			input_report_key(sdata->input, KEY_HOMEPAGE, 0);
			input_sync(sdata->input);
		}
		break;

	default:
		break;
	}
}

static void s6sy761_handle_events(struct s6sy761_data *sdata, u8 n_events)
{
	int i;

	for (i = 0; i < n_events; i++) {
		u8 *event = &sdata->data[i * S6SY761_EVENT_SIZE];
		u8 event_id = event[0] & S6SY761_MASK_EID;

		if (!event[0])
			return;

		switch (event_id) {
		case S6SY761_EVENT_ID_COORDINATE:
			s6sy761_handle_coordinates(sdata, event);
			break;

		case S6SY761_EVENT_ID_GESTURE:
			s6sy761_handle_gesture(sdata, event);
			break;

		case S6SY761_EVENT_ID_STATUS:
		default:
			break;
		}
	}
}

static irqreturn_t s6sy761_irq_handler(int irq, void *dev)
{
	struct s6sy761_data *sdata = dev;
	int ret;
	u8 n_events;

	ret = i2c_smbus_read_i2c_block_data(sdata->client,
					    S6SY761_READ_ONE_EVENT,
					    S6SY761_EVENT_SIZE,
					    sdata->data);
	if (ret < 0) {
		dev_err(&sdata->client->dev, "failed to read events\n");
		return IRQ_HANDLED;
	}

	if (!sdata->data[0])
		return IRQ_HANDLED;

	n_events = sdata->data[7] & S6SY761_MASK_LEFT_EVENTS;
	if (unlikely(n_events > S6SY761_EVENT_COUNT - 1))
		return IRQ_HANDLED;

	if (n_events) {
		ret = s6sy761_read_events(sdata, n_events);
		if (ret < 0) {
			dev_err(&sdata->client->dev, "failed to read events\n");
			return IRQ_HANDLED;
		}
	}

	s6sy761_handle_events(sdata, n_events + 1);

	return IRQ_HANDLED;
}

static int s6sy761_input_open(struct input_dev *dev)
{
	struct s6sy761_data *sdata = input_get_drvdata(dev);
	int ret;

	mutex_lock(&sdata->lock);
	if (sdata->in_lpm)
		ret = s6sy761_exit_lpm_locked(sdata);
	else
		ret = i2c_smbus_write_byte(sdata->client, S6SY761_SENSE_ON);
	mutex_unlock(&sdata->lock);

	return ret;
}

static void s6sy761_input_close(struct input_dev *dev)
{
	struct s6sy761_data *sdata = input_get_drvdata(dev);
	int ret;

	mutex_lock(&sdata->lock);
	if (sdata->wake_gesture) {
		ret = s6sy761_enter_lpm_locked(sdata);
		if (ret)
			dev_err(&sdata->client->dev,
				"failed to enter LPM on close: %d\n", ret);
	} else {
		ret = i2c_smbus_write_byte(sdata->client, S6SY761_SENSE_OFF);
		if (ret)
			dev_err(&sdata->client->dev,
				"failed to turn off sensing\n");
	}
	mutex_unlock(&sdata->lock);
}

static ssize_t s6sy761_sysfs_devid(struct device *dev,
				   struct device_attribute *attr, char *buf)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%#x\n", sdata->devid);
}

static ssize_t glove_mode_show(struct device *dev,
			       struct device_attribute *attr, char *buf)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u\n", sdata->glove_mode ? 1 : 0);
}

static ssize_t glove_mode_store(struct device *dev,
				struct device_attribute *attr,
				const char *buf, size_t count)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	bool val;
	int ret;

	ret = kstrtobool(buf, &val);
	if (ret)
		return ret;

	mutex_lock(&sdata->lock);
	sdata->glove_mode = val;
	if (sdata->powered && !sdata->in_lpm)
		ret = s6sy761_apply_touch_function(sdata);
	mutex_unlock(&sdata->lock);

	return ret < 0 ? ret : count;
}

static ssize_t wake_gesture_show(struct device *dev,
				 struct device_attribute *attr, char *buf)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u\n", sdata->wake_gesture);
}

static ssize_t wake_gesture_store(struct device *dev,
				  struct device_attribute *attr,
				  const char *buf, size_t count)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	unsigned int val;
	int ret;

	ret = kstrtouint(buf, 0, &val);
	if (ret)
		return ret;

	if (val & ~S6SY761_WAKE_MASK)
		return -EINVAL;

	mutex_lock(&sdata->lock);
	sdata->wake_gesture = (u8)val;
	mutex_unlock(&sdata->lock);

	return count;
}

static ssize_t lpm_mode_show(struct device *dev,
			     struct device_attribute *attr, char *buf)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);

	return sysfs_emit(buf, "%u\n", sdata->in_lpm ? 1 : 0);
}

static ssize_t lpm_mode_store(struct device *dev,
			      struct device_attribute *attr,
			      const char *buf, size_t count)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	bool val;
	int ret;

	ret = kstrtobool(buf, &val);
	if (ret)
		return ret;

	mutex_lock(&sdata->lock);
	if (val)
		ret = s6sy761_enter_lpm_locked(sdata);
	else
		ret = s6sy761_exit_lpm_locked(sdata);
	mutex_unlock(&sdata->lock);

	return ret < 0 ? ret : count;
}

static DEVICE_ATTR(devid, 0444, s6sy761_sysfs_devid, NULL);
static DEVICE_ATTR_RW(glove_mode);
static DEVICE_ATTR_RW(wake_gesture);
static DEVICE_ATTR_RW(lpm_mode);

static struct attribute *s6sy761_sysfs_attrs[] = {
	&dev_attr_devid.attr,
	&dev_attr_glove_mode.attr,
	&dev_attr_wake_gesture.attr,
	&dev_attr_lpm_mode.attr,
	NULL
};
ATTRIBUTE_GROUPS(s6sy761_sysfs);

static int s6sy761_power_on(struct s6sy761_data *sdata)
{
	u8 buffer[S6SY761_EVENT_SIZE];
	u8 event;
	int ret;

	ret = regulator_bulk_enable(ARRAY_SIZE(sdata->regulators),
				    sdata->regulators);
	if (ret)
		return ret;

	msleep(140);

	/* double check whether the touch is functional */
	ret = i2c_smbus_read_i2c_block_data(sdata->client,
					    S6SY761_READ_ONE_EVENT,
					    S6SY761_EVENT_SIZE,
					    buffer);
	if (ret < 0)
		return ret;

	event = (buffer[0] >> 2) & 0xf;

	if ((event != S6SY761_EVENT_INFO &&
	     event != S6SY761_EVENT_VENDOR_INFO) ||
	    buffer[1] != S6SY761_INFO_BOOT_COMPLETE) {
		return -ENODEV;
	}

	ret = i2c_smbus_read_byte_data(sdata->client, S6SY761_BOOT_STATUS);
	if (ret < 0)
		return ret;

	/* for some reasons the device might be stuck in the bootloader */
	if (ret != S6SY761_BS_APPLICATION)
		return -ENODEV;

	/* replay stateful touch functionality mask (TOUCH|PALM|WET + optional GLOVE) */
	ret = s6sy761_apply_touch_function(sdata);
	if (ret)
		return ret;

	sdata->powered = true;
	sdata->in_lpm = false;

	return 0;
}

static int s6sy761_hw_init(struct s6sy761_data *sdata,
			   unsigned int *max_x, unsigned int *max_y)
{
	u8 buffer[S6SY761_PANEL_ID_SIZE]; /* larger read size */
	int ret;

	ret = s6sy761_power_on(sdata);
	if (ret)
		return ret;

	ret = i2c_smbus_read_i2c_block_data(sdata->client,
					    S6SY761_DEVICE_ID,
					    S6SY761_DEVID_SIZE,
					    buffer);
	if (ret < 0)
		return ret;

	sdata->devid = get_unaligned_be16(buffer + 1);

	ret = i2c_smbus_read_i2c_block_data(sdata->client,
					    S6SY761_PANEL_INFO,
					    S6SY761_PANEL_ID_SIZE,
					    buffer);
	if (ret < 0)
		return ret;

	*max_x = get_unaligned_be16(buffer);
	*max_y = get_unaligned_be16(buffer + 2);

	/* if no tx channels defined, at least keep one */
	sdata->tx_channel = max_t(u8, buffer[8], 1);

	ret = i2c_smbus_read_byte_data(sdata->client,
				       S6SY761_FIRMWARE_INTEGRITY);
	if (ret < 0)
		return ret;
	else if (ret != S6SY761_FW_OK)
		return -ENODEV;

	return 0;
}

static void s6sy761_power_off(void *data)
{
	struct s6sy761_data *sdata = data;

	disable_irq(sdata->client->irq);
	sdata->powered = false;
	sdata->in_lpm = false;
	regulator_bulk_disable(ARRAY_SIZE(sdata->regulators),
			       sdata->regulators);
}

static int s6sy761_probe(struct i2c_client *client)
{
	struct s6sy761_data *sdata;
	unsigned int max_x, max_y;
	int err;

	if (!i2c_check_functionality(client->adapter, I2C_FUNC_I2C |
						I2C_FUNC_SMBUS_BYTE_DATA |
						I2C_FUNC_SMBUS_I2C_BLOCK))
		return -ENODEV;

	sdata = devm_kzalloc(&client->dev, sizeof(*sdata), GFP_KERNEL);
	if (!sdata)
		return -ENOMEM;

	mutex_init(&sdata->lock);
	i2c_set_clientdata(client, sdata);
	sdata->client = client;
	sdata->wake_gesture = S6SY761_WAKE_DEFAULT;
	sdata->glove_mode = false;

	sdata->regulators[S6SY761_REGULATOR_VDD].supply = "vdd";
	sdata->regulators[S6SY761_REGULATOR_AVDD].supply = "avdd";
	err = devm_regulator_bulk_get(&client->dev,
				      ARRAY_SIZE(sdata->regulators),
				      sdata->regulators);
	if (err)
		return err;

	err = devm_add_action_or_reset(&client->dev, s6sy761_power_off, sdata);
	if (err)
		return err;

	err = s6sy761_hw_init(sdata, &max_x, &max_y);
	if (err)
		return err;

	sdata->input = devm_input_allocate_device(&client->dev);
	if (!sdata->input)
		return -ENOMEM;

	sdata->input->name = S6SY761_DEV_NAME;
	sdata->input->id.bustype = BUS_I2C;
	sdata->input->open = s6sy761_input_open;
	sdata->input->close = s6sy761_input_close;

	input_set_capability(sdata->input, EV_KEY, KEY_WAKEUP);
	input_set_capability(sdata->input, EV_KEY, KEY_HOMEPAGE);

	input_set_abs_params(sdata->input, ABS_MT_POSITION_X, 0, max_x, 0, 0);
	input_set_abs_params(sdata->input, ABS_MT_POSITION_Y, 0, max_y, 0, 0);
	input_set_abs_params(sdata->input, ABS_MT_TOUCH_MAJOR, 0, 255, 0, 0);
	input_set_abs_params(sdata->input, ABS_MT_TOUCH_MINOR, 0, 255, 0, 0);
	input_set_abs_params(sdata->input, ABS_MT_PRESSURE, 0, 255, 0, 0);

	touchscreen_parse_properties(sdata->input, true, &sdata->prop);

	if (!input_abs_get_max(sdata->input, ABS_X) ||
	    !input_abs_get_max(sdata->input, ABS_Y)) {
		dev_warn(&client->dev, "the axis have not been set\n");
	}

	err = input_mt_init_slots(sdata->input, sdata->tx_channel,
				  INPUT_MT_DIRECT);
	if (err)
		return err;

	input_set_drvdata(sdata->input, sdata);

	err = input_register_device(sdata->input);
	if (err)
		return err;

	err = devm_request_threaded_irq(&client->dev, client->irq, NULL,
					s6sy761_irq_handler,
					IRQF_TRIGGER_LOW | IRQF_ONESHOT,
					"s6sy761_irq", sdata);
	if (err)
		return err;

	device_init_wakeup(&client->dev, true);
	pm_runtime_enable(&client->dev);

	return 0;
}

static void s6sy761_remove(struct i2c_client *client)
{
	pm_runtime_disable(&client->dev);
}

static int s6sy761_runtime_suspend(struct device *dev)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	int ret;

	mutex_lock(&sdata->lock);
	if (sdata->in_lpm) {
		mutex_unlock(&sdata->lock);
		return 0;
	}
	ret = i2c_smbus_write_byte_data(sdata->client,
					S6SY761_APPLICATION_MODE,
					S6SY761_APP_SLEEP);
	mutex_unlock(&sdata->lock);

	return ret;
}

static int s6sy761_runtime_resume(struct device *dev)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	int ret;

	mutex_lock(&sdata->lock);
	if (sdata->in_lpm) {
		mutex_unlock(&sdata->lock);
		return 0;
	}
	ret = i2c_smbus_write_byte_data(sdata->client,
					S6SY761_APPLICATION_MODE,
					S6SY761_APP_NORMAL);
	mutex_unlock(&sdata->lock);

	return ret;
}

static int s6sy761_suspend(struct device *dev)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	int ret = 0;

	mutex_lock(&sdata->lock);
	if (sdata->wake_gesture && device_may_wakeup(dev)) {
		ret = s6sy761_enter_lpm_locked(sdata);
		if (!ret) {
			if (!sdata->irq_wake_enabled) {
				enable_irq_wake(sdata->client->irq);
				sdata->irq_wake_enabled = true;
			}
			mutex_unlock(&sdata->lock);
			return 0;
		}
		dev_warn(dev, "LPM suspend failed (%d), falling back to power off\n", ret);
	}

	s6sy761_release_all_fingers(sdata);
	s6sy761_power_off(sdata);
	mutex_unlock(&sdata->lock);

	return 0;
}

static int s6sy761_resume(struct device *dev)
{
	struct s6sy761_data *sdata = dev_get_drvdata(dev);
	int ret;

	mutex_lock(&sdata->lock);
	if (sdata->in_lpm) {
		if (sdata->irq_wake_enabled) {
			disable_irq_wake(sdata->client->irq);
			sdata->irq_wake_enabled = false;
		}
		ret = s6sy761_exit_lpm_locked(sdata);
		mutex_unlock(&sdata->lock);
		return ret;
	}

	enable_irq(sdata->client->irq);
	ret = s6sy761_power_on(sdata);
	mutex_unlock(&sdata->lock);

	return ret;
}

static const struct dev_pm_ops s6sy761_pm_ops = {
	SYSTEM_SLEEP_PM_OPS(s6sy761_suspend, s6sy761_resume)
	RUNTIME_PM_OPS(s6sy761_runtime_suspend, s6sy761_runtime_resume, NULL)
};

#ifdef CONFIG_OF
static const struct of_device_id s6sy761_of_match[] = {
	{ .compatible = "samsung,s6sy761", },
	{ },
};
MODULE_DEVICE_TABLE(of, s6sy761_of_match);
#endif

static const struct i2c_device_id s6sy761_id[] = {
	{ "s6sy761" },
	{ }
};
MODULE_DEVICE_TABLE(i2c, s6sy761_id);

static struct i2c_driver s6sy761_driver = {
	.driver = {
		.name = S6SY761_DEV_NAME,
		.dev_groups = s6sy761_sysfs_groups,
		.of_match_table = of_match_ptr(s6sy761_of_match),
		.pm = pm_ptr(&s6sy761_pm_ops),
	},
	.probe = s6sy761_probe,
	.remove = s6sy761_remove,
	.id_table = s6sy761_id,
};

module_i2c_driver(s6sy761_driver);

MODULE_AUTHOR("Andi Shyti <andi@etezian.org>");
MODULE_DESCRIPTION("Samsung S6SY761 Touch Screen (Stateful Wake/Glove)");
MODULE_LICENSE("GPL v2");
'''

def main():
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <kernel-src-dir>", file=sys.stderr)
        sys.exit(1)
    target = Path(sys.argv[1]) / "drivers/input/touchscreen/s6sy761.c"
    if not target.exists():
        print(f"ERROR: {target} not found", file=sys.stderr)
        sys.exit(1)
    target.write_text(NEW_S6SY761_C, encoding="utf-8")
    print(f"Patched {target} ({len(NEW_S6SY761_C)} bytes)")

if __name__ == "__main__":
    main()
